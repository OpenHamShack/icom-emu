"""Per-release stock/repack boot equivalence and startup RAM marker sweep.

Only local QEMU FIFO chardevs, no networking/TX. Artifacts must stay outside git.
Run with PYTHONPATH=tools python -m fwmod.radios.ic705.emulator --stock FILE
--dat REPACK --out /tmp/705check. Restricted or feature builds are refused.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from ...cli import _guard_output
from ...emu_transport import Endpoint, Qmp
from ...engine import Build
from ...errors import RecipeError

REPO = Path(__file__).resolve().parents[4]
TOOLS = REPO / 'machines/ic705/tools'
MARK_START, MARK_END = 0x2036a000, 0x2037f000
E140_SCREEN_SHA256 = '93441cb9dc7940d545ce79f1ccaf7c9aa2cf094cbd53becb1840a6d86f44dd1d'


def boot(dat, out, markers=False, prefill_markers=True, reference=None):
    out.mkdir(parents=True, exist_ok=True)
    stamp = out/'input.md5'
    digest = hashlib.md5(dat.read_bytes()).hexdigest()
    if (not stamp.exists() or stamp.read_text().strip() != digest or
            not all((out/p).exists() for p in ('flash.bin', 'fpga-flash.bin', 'info.json'))):
        subprocess.run([sys.executable, str(TOOLS/'build_flash.py'), '--dat', str(dat),
                        '--out-dir', str(out)], check=True, stdout=subprocess.DEVNULL)
        stamp.write_text(digest+'\n')
    info = json.loads((out/'info.json').read_text())
    qemu = REPO/'qemu/qemu-src/build/qemu-system-arm'
    if not qemu.exists():
        raise RecipeError('build the pinned QEMU first', 'E_NO_TABLE')
    marker = bytes((i*73+41) % 256 for i in range(MARK_END-MARK_START))
    with tempfile.TemporaryDirectory(prefix='705-fwmod-') as tmp:
        tmp = Path(tmp)
        ep, fp = Endpoint(tmp/'qmp'), Endpoint(tmp/'fp')
        cmd = [str(qemu), '-M', 'icom-ic705', '-display', 'none', '-serial', 'none',
               '-monitor', 'none', '-kernel', str(out/'flash.bin'),
               '-drive', f'if=mtd,format=raw,readonly=on,file={out/"fpga-flash.bin"}',
               '-icount', 'shift=3,sleep=off', '-rtc', 'base=2026-11-21T12:00:00,clock=vm',
               '-qmp', f'pipe:{ep.path}', '-chardev', f'pipe,id=fpctl,path={fp.path}',
               '-d', 'guest_errors', '-D', str(out/'qemu.log'),
               *info['qemu_args']]
        if markers and prefill_markers:
            marker_path = tmp/'marker.bin'
            marker_path.write_bytes(marker)
            cmd += ['-device', f'loader,file={marker_path},addr={MARK_START},force-raw=on']
        with (out/'stderr.log').open('w') as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
            try:
                q = Qmp(ep)
                def call(name, **kw):
                    reply = q.cmd(name, **kw)
                    if 'error' in reply:
                        raise RuntimeError(reply['error'])
                    return reply['return']
                def now():
                    return call('qom-get', path='/machine', property='vclock-ms')
                def until(ms):
                    deadline = time.monotonic()+600
                    while now() < ms:
                        if proc.poll() is not None or time.monotonic() > deadline:
                            raise RuntimeError('QEMU exited or boot timed out')
                        time.sleep(0.1)
                def panel(command):
                    fp.sendall(command.encode()+b'\n')
                    answer = b''
                    while b'\n' not in answer:
                        answer += fp.recv(4096)
                    if not answer.startswith(b'ok'):
                        raise RuntimeError(f'front panel refused {command}: {answer!r}')
                def sweep():
                    call('stop')
                    path = tmp/'readback.bin'
                    call('pmemsave', val=MARK_START, size=len(marker), filename=str(path))
                    got = path.read_bytes()
                    call('cont')
                    if got != marker:
                        raise RuntimeError('RAM marker overwritten')
                    return {'start': hex(MARK_START), 'length': len(got),
                            'md5': hashlib.md5(got).hexdigest()}
                until(40000)
                call('stop')
                screen = out/'main.ppm'
                call('screendump', filename=str(screen.resolve()))
                status = call('query-status')['status']
                call('cont')
                data = screen.read_bytes()
                if reference is None:
                    main_screen = hashlib.sha256(data).hexdigest() == E140_SCREEN_SHA256
                else:
                    # Reuse the matrix's main-screen/error-dialog detector, without
                    # running its dial, PTT or power tests.
                    sys.path.insert(0, str(TOOLS))
                    from PIL import Image
                    from fw_matrix import (diff_frac, error_dialog, mean_level,
                                           MAIN_MAX_DIFF, ERROR_ICON_MIN_PIXELS)
                    with Image.open(screen) as im, Image.open(reference) as ref:
                        main_screen = (mean_level(im) > 8 and
                                       error_dialog(im) < ERROR_ICON_MIN_PIXELS and
                                       diff_frac(im, ref) <= MAIN_MAX_DIFF)
                if not main_screen or status != 'paused':
                    raise RuntimeError('stock main-screen check failed')
                result = {'main_screen': {'length': len(data), 'md5': hashlib.md5(data).hexdigest()},
                          'boot': 'PASS', 'main_screen_check': 'PASS',
                          'qemu_args': info['qemu_args']}
                if markers:
                    result['markers_at_40s'] = sweep()
                    # Exercise the menu and SET renderer without touching a TX control.
                    panel('key MENU 1')
                    until(40300)
                    panel('key MENU 0')
                    until(42000)
                    panel('tap 433 180')
                    until(45000)
                    panel('key EXIT 1')
                    until(45300)
                    panel('key EXIT 0')
                    until(80000)
                    result['markers_at_80s_after_ui'] = sweep()
                call('quit')
                proc.wait(timeout=10)
                return result
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                ep.close()
                fp.close()


def main(args=None):
    if args is None:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--stock', type=Path, required=True)
        parser.add_argument('--dat', type=Path, required=True)
        parser.add_argument('--out', type=Path, required=True)
        args = parser.parse_args()
    if getattr(args, 'sd_update', False):
        raise RecipeError('705 SD updater rehearsal is not implemented here', 'E_NO_TABLE')
    stock = args.stock.read_bytes()
    if getattr(args, 'manifest', None) and json.loads(args.manifest.read_text()).get('recipes'):
        raise RecipeError('705 emulator harness accepts only a recipe-free stock repack', 'E_NO_TABLE')
    build = Build(stock)
    expected, _ = build.seal()
    if args.dat.read_bytes() != expected:
        raise RecipeError('705 emulator harness accepts only the proved stock repack; no TX builds', 'E_NO_TABLE')
    out = (args.out or Path(tempfile.mkdtemp(prefix='705-fwmod-check-'))).resolve()
    _guard_output(out)
    if out.exists() and any(out.iterdir()):
        raise RecipeError('emulator artifact directory must be empty', 'E_PARAMETER')
    screen_reference = None
    if build.identity.version != '1.40-E':
        # Other stock releases legitimately render different version/region pixels.
        # Anchor the main-screen detector to the same E140 regression as matrix.py.
        anchor = REPO/'private/ic705/705E140.dat'
        if not anchor.is_file():
            raise RecipeError('non-E140 verification also needs private/ic705/705E140.dat '
                              'as the main-screen reference', 'E_NO_TABLE')
        boot(anchor, out/'reference')
        screen_reference = (out/'reference/main.ppm').resolve()
    reference = boot(args.stock.resolve(), out/'stock', markers=bool(build.profile.regions),
                     reference=screen_reference)
    repack = boot(args.dat.resolve(), out/'repack', reference=screen_reference)
    if reference['main_screen'] != repack['main_screen']:
        raise RuntimeError('stock/repack screens differ')
    report = {'stock': build.identity.as_json(), 'reference': reference, 'repack': repack,
              'restricted_tx': 'excluded', 'features': []}
    (out/'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
