"""Per-release stock/repack boots and RAM candidate sweeps, without TX.

bash -c \
  'PYTHONPATH=tools "$PY" -m fwmod.radios.ic705.matrix --firmware private/ic705/firmware \
   --out "$RUNNER_OUT" --jobs 4'
Then run both machines/ic705/tools/regress_boot.sh and machines/ic7300/tools/regress_boot.sh
through the build-host runner. Reports never grant RAM permission automatically.

Inside the build host container itself, there is no runner to ssh to:
run the module directly with python3 and --out scratch/...
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil

from ...cli import _guard_output
from ...engine import Build, load_recipe, recipe_bytes
from .codec import md5, RAM_START, RAM_END
from .emulator import boot


def release(name, entry, firmware, out, reference):
    stock = (firmware/entry['dat']['file']).resolve()
    out.mkdir(parents=True)
    b = Build(stock.read_bytes())
    data, manifest = b.seal()
    assert {'length': len(data), 'md5': md5(data)} == b.profile.facts['stock_repack']
    repack = out/'repack.dat'
    repack.write_bytes(data)
    (out/'repack.json').write_text(json.dumps(manifest, indent=2)+'\n')
    result = {'identity': b.identity.as_json(), 'repack': b.profile.facts['stock_repack'],
              'restricted_tx': 'excluded', 'features': []}
    try:
        original = boot(stock, out/'stock', reference=reference)
        encoded = boot(repack, out/'repack', reference=reference)
        assert original['main_screen'] == encoded['main_screen'], 'stock/repack screens differ'
        result.update(boot='PASS', stock=original, encoded=encoded)
        try:
            result['ram_sweep'] = boot(stock, out/'marker', markers=True, reference=reference)
            result['ram_sweep']['status'] = 'PASS'
        except Exception as e:
            result['ram_sweep'] = {'status': 'UNAVAILABLE', 'reason': str(e)}
        if 'fwmod-ram' in b.profile.regions:
            assert result['ram_sweep']['status'] == 'PASS', 'declared RAM failed its marker sweep'
            marker = bytes((i*73+41) % 256 for i in range(RAM_END-RAM_START))
            recipe = {'fwmod': 1, 'id': 'ram-marker', 'title': 'RAM marker',
                      'summary': 'Synthetic emulator RAM proof', 'restricted': False,
                      'default': 'off', 'warnings': [], 'firmware': [b.identity.as_json()],
                      'ops': [{'op': 'write_into_padding', 'region': 'fwmod-ram',
                               'at': hex(RAM_START), 'bytes': marker.hex()}]}
            b.apply(load_recipe(recipe_bytes(recipe)))
            marked, _ = b.seal()
            path = out/'encoded-marker.dat'
            path.write_bytes(marked)
            result['encoded_ram_sweep'] = boot(path, out/'encoded-marker', markers=True,
                                               prefill_markers=False, reference=reference)
    finally:
        # Keep private screenshots/logs and hash reports, discard large intermediates.
        for sub in out.iterdir():
            if sub.is_dir():
                for filename in ('flash.bin', 'fpga-flash.bin'):
                    (sub/filename).unlink(missing_ok=True)
        repack.unlink(missing_ok=True)
        (out/'encoded-marker.dat').unlink(missing_ok=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=Path(os.environ.get('RUNNER_OUT', 'scratch/705-matrix')))
    parser.add_argument('--jobs', type=int, choices=range(1, 17), default=4)
    a = parser.parse_args()
    _guard_output(a.out)
    a.out.mkdir(parents=True, exist_ok=True)
    if any(a.out.iterdir()):
        parser.error('--out must be empty')
    entries = json.loads((a.firmware/'MANIFEST.json').read_text())['releases']
    anchor = (a.firmware/entries['705E140']['dat']['file']).resolve()
    boot(anchor, a.out/'reference')  # Exact existing E140 regression hash, never updated.
    reference = (a.out/'reference/main.ppm').resolve()
    results = {}
    with ThreadPoolExecutor(max_workers=a.jobs) as pool:
        futures = {pool.submit(release, name, entry, a.firmware, a.out/name, reference): name
                   for name, entry in sorted(entries.items())}
        for future in as_completed(futures):
            name = futures[future]
            try:
                results[name] = future.result()
            except Exception as e:
                results[name] = {'boot': 'FAIL', 'reason': str(e)}
            print(name, results[name]['boot'], flush=True)
            (a.out/'results.json').write_text(json.dumps(results, indent=2)+'\n')
    shutil.rmtree(a.out/'reference')
    return int(any(r['boot'] != 'PASS' for r in results.values()))


if __name__ == '__main__':
    raise SystemExit(main())
