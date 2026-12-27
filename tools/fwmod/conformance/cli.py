"""Execute the public CLI and inspect its artifacts, keeping binaries in scratch/."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import tempfile

from .. import cli
from ..engine import md5


def execute(inp, stock, build):
    root = cli.REPO/'scratch'
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fwmod-cli-', dir=root) as work:
        work = Path(work)
        source = work/'stock.dat'
        source.write_bytes(stock)
        output = work/'out.dat'
        kind = inp.get('kind', 'repack')
        command = 'stock' if kind == 'stock' else 'build'
        argv = [command, '--stock', str(source), '-o', str(output)]
        if kind not in ('stock', 'empty-build'):
            argv.append('--repack')
        if kind == 'mixed':
            argv += ['--region', 'eur']
        elif kind == 'unsafe':
            # The command must refuse before trying to create this path.
            output = cli.REPO/'tasks/forbidden-repack.dat'
            argv[4] = str(output)
        elif kind == 'external':
            output = work.parent.parent.parent/'forbidden-repack.dat'
            argv[4] = str(output)
        elif kind == 'unsafe-manifest':
            argv += ['--manifest', str(cli.REPO/'tasks/forbidden-manifest.json')]
        elif kind == 'unsafe-diff':
            argv += ['--diff', str(cli.REPO/'tasks/forbidden-repack.diff')]
        elif kind == 'alias':
            argv += ['--manifest', str(output)]
        elif kind == 'overwrite-stock':
            output = source
            argv[4] = str(source)
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(argv)
        assert source.read_bytes() == stock, 'CLI overwrote stock input'
        if status:
            match = re.search(r'refused \[([A-Z_]+)\]', stderr.getvalue())
            assert match, stderr.getvalue()
            assert not output.exists() or output == source, 'refusal wrote output'
            assert not list(work.glob('out.*')), 'refusal left partial artifacts'
            return {'exit': status, 'code': match[1], 'artifacts': False}
        output_bytes = output.read_bytes()
        if kind == 'stock':
            assert output_bytes == stock
            return {'exit': 0, 'md5': md5(output_bytes), 'length': len(output_bytes),
                    'untouched': True}
        build.codec.verify(stock, output_bytes, build.image)
        manifest = json.loads(output.with_suffix('.json').read_text())
        assert manifest['output']['container_md5'] == md5(output_bytes)
        assert manifest['output']['size'] == len(output_bytes)
        assert manifest['stock'] == {**build.identity.as_json(), 'size': len(stock)}
        assert manifest['recipes'] == [] and manifest['changes'] == []
        assert output.with_suffix('.diff').read_text() == build.diff_text()
        return {'exit': 0, 'md5': md5(output_bytes), 'length': len(output_bytes),
                'manifest': True, 'diff': True, 'roundtrip': True}
