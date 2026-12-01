# Package a fresh database and the runtime needed to open the calculator locally.

import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
WINDOWS_PYTHON = '3.13.17'
RUNTIME_MODULES = ('__init__', '__main__', 'analysis', 'costs', 'customers', 'dataset', 'distribution',
                   'export', 'opportunities', 'periods', 'pricing', 'sku', 'stockout', 'store')
MAC_REQUIREMENTS = ('numpy>=1.24', 'scipy>=1.10', 'openpyxl>=3.1', 'pyinstaller>=6,<7')


def mac_environment():
    # Isolate dependency discovery from packages in the developer's environment.
    excluded = {'PYTHONPATH', 'PYTHONHOME', 'DYLD_LIBRARY_PATH', 'DYLD_FALLBACK_LIBRARY_PATH', 'LD_LIBRARY_PATH'}
    env = {key: value for key, value in os.environ.items() if key not in excluded}
    env['PYTHONNOUSERSITE'] = '1'
    identity = f'{sys.executable}|{sys.version}|{platform.machine()}|{MAC_REQUIREMENTS}'
    cache = ROOT / '_cache' / 'client-build' / ('isolated-' + hashlib.sha256(identity.encode()).hexdigest()[:12])
    python = cache / 'python' / 'bin' / 'python'
    ready = cache / 'dependencies.json'
    cache.mkdir(parents=True, exist_ok=True)
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(cache / 'python')], check=True, env=env)
    if not ready.is_file():
        print('Preparing the Mac packaging environment. This setup is reused on later builds.', flush=True)
        subprocess.run([str(python), '-m', 'pip', 'install', '--only-binary=:all:', *MAC_REQUIREMENTS], check=True, env=env)
        ready.write_text(json.dumps(MAC_REQUIREMENTS))
    env['PYINSTALLER_CONFIG_DIR'] = str(cache / 'config')
    return python, cache, env


def main():
    parser = argparse.ArgumentParser(description='Create a standalone client ZIP from the prepared Dataset.')
    parser.add_argument('--platform', choices=('mac', 'windows'), default='mac' if platform.system() == 'Darwin' else 'windows')
    parser.add_argument('--native', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--rebuild', action='store_true', help='Rebuild the Mac runtime cache from scratch.')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    args = parser.parse_args()
    if args.platform == 'mac' and platform.system() != 'Darwin':
        parser.error('Build the Mac package on a Mac.')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = 'Cost-to-Serve-Demo-Mac' if args.platform == 'mac' else 'Cost-to-Serve-Demo-Windows'
    archive = output / f'{name}.zip'
    with tempfile.TemporaryDirectory(prefix='cts-client-') as scratch:
        stage = Path(scratch)
        package = stage / name
        package.mkdir()
        database = package / 'data' / 'calculator.sqlite3'
        from calculator.store import build_database
        build_database(database)
        import sqlite3
        with sqlite3.connect(database) as db:
            db.execute('VACUUM')
        dependencies = []
        if args.platform == 'mac':
            python, cache, build_env = mac_environment()
            subprocess.run([
                str(python), '-m', 'PyInstaller', '--noconfirm', '--onedir',
                *(['--clean'] if args.rebuild else []),
                '--name', 'runtime', '--paths', str(ROOT),
                '--exclude-module', 'pandas', '--exclude-module', 'matplotlib',
                '--exclude-module', 'IPython', '--exclude-module', 'pytest',
                '--exclude-module', 'calculator.preparation',
                '--exclude-module', 'calculator.containerboard',
                '--exclude-module', 'calculator.paperboard',
                '--exclude-module', 'calculator.snapshots',
                '--exclude-module', '__main__',
                '--distpath', str(cache / 'dist'), '--workpath', str(cache / 'build'),
                '--specpath', str(cache),
                '--add-data', f'{ROOT / "calculator/static"}:calculator/static',
                '--add-data', f'{ROOT / "calculator/masters/stockout_assumptions.json"}:calculator/masters',
                '--add-data', f'{ROOT / "calculator/masters/sku_rules.json"}:calculator/masters',
                '--add-data', f'{ROOT / "calculator/masters/demo_context.json"}:calculator/masters',
                str(ROOT / 'scripts/client_launcher.py'),
            ], check=True, cwd=ROOT, env=build_env)
            shutil.copytree(cache / 'dist' / 'runtime', package / 'runtime', symlinks=True)
            subprocess.run([str(package / 'runtime' / 'runtime'), '--check'], check=True, env=build_env, timeout=60)
            command = package / 'Start.command'
            command.write_text('#!/bin/sh\ncd -- "$(dirname -- "$0")" || exit 1\n./runtime/runtime\nif [ "$?" -ne 0 ]; then\n  printf "Press Enter to close this window."\n  read answer\nfi\n')
            command.chmod(0o755)
            setup = (f'MAC\n1. Double-click {name}.zip to extract it.\n'
                     f'2. Open the extracted {name} folder.\n'
                     '3. Double-click Start.command.\n'
                     '4. The calculator opens in your browser. Keep Terminal open.\n'
                     '5. To stop, click Terminal and press Control + C.\n')
            compatibility = 'Apple Silicon Mac' if platform.machine() == 'arm64' else 'Intel Mac'
        else:
            runtime = package / 'runtime'
            runtime.mkdir()
            source_url = f'https://www.python.org/ftp/python/{WINDOWS_PYTHON}/python-{WINDOWS_PYTHON}-embed-amd64.zip'
            embedded = stage / 'python.zip'
            with urlopen(source_url, timeout=90) as response, embedded.open('wb') as target:
                shutil.copyfileobj(response, target)
            with ZipFile(embedded) as bundle:
                bundle.extractall(runtime)
            wheels = stage / 'wheels'
            subprocess.run([
                sys.executable, '-m', 'pip', 'download', '--only-binary=:all:',
                '--platform', 'win_amd64', '--python-version', '3.13',
                '--implementation', 'cp', '--abi', 'cp313', '--dest', str(wheels),
                'numpy>=1.24', 'scipy>=1.10', 'openpyxl>=3.1',
            ], check=True)
            site = runtime / 'Lib' / 'site-packages'
            site.mkdir(parents=True)
            for wheel in sorted(wheels.glob('*.whl')):
                with ZipFile(wheel) as bundle:
                    for member in bundle.infolist():
                        path = Path(member.filename)
                        parts = path.parts
                        if parts[0].endswith('.data'):
                            if len(parts) < 3 or parts[1] not in ('purelib', 'platlib'):
                                continue
                            path = Path(*parts[2:])
                        if member.is_dir():
                            continue
                        destination = site / path
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        destination.write_bytes(bundle.read(member))
                dependencies.append({'file': wheel.name, 'sha256': hashlib.sha256(wheel.read_bytes()).hexdigest()})
            # Explicit paths keep the runtime independent of installed Python and PYTHONPATH.
            (runtime / 'python313._pth').write_text('python313.zip\n.\nLib/site-packages\n..\nimport site\n')
            shutil.copy2(ROOT / 'scripts/client_launcher.py', package / 'start.py')
            code = package / 'calculator'
            code.mkdir()
            for module in RUNTIME_MODULES:
                shutil.copy2(ROOT / 'calculator' / f'{module}.py', code / f'{module}.py')
            shutil.copytree(ROOT / 'calculator/static', code / 'static')
            (code / 'masters').mkdir()
            for filename in ('stockout_assumptions.json', 'sku_rules.json', 'demo_context.json'):
                shutil.copy2(ROOT / 'calculator/masters' / filename, code / 'masters' / filename)
            (package / 'Start.cmd').write_bytes(b'@echo off\r\ncd /d "%~dp0"\r\nruntime\\python.exe start.py\r\nif errorlevel 1 pause\r\n')
            setup = (f'WINDOWS\n1. Right-click {name}.zip and select Extract All, then Extract.\n'
                     f'2. Open the extracted {name} folder.\n'
                     '3. Double-click Start.cmd.\n'
                     '4. The calculator opens in your browser. Keep the command window open.\n'
                     '5. To stop, click the command window and press Ctrl + C.\n')
            compatibility = 'Windows 10 or 11, 64-bit Intel/AMD'
            dependencies.insert(0, {'file': embedded.name, 'url': source_url,
                                    'sha256': hashlib.sha256(embedded.read_bytes()).hexdigest()})
        (package / 'READ ME FIRST.txt').write_text(
            'Cost-to-Serve Calculator\n\n' + setup +
            '\nNext time, open the same folder and double-click Start again.\n'
            'Keep all extracted files together. The calculator runs locally and works offline.\n'
            f'Computer: {compatibility}.\n'
            'If your company blocks Start, contact your IT team.\n')
        manifests = {family: json.loads((ROOT / 'Dataset' / family / 'manifest.json').read_text())
                     for family in ('Containerboard', 'Paperboard')}
        with database.open('rb') as source:
            digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(1 << 20), b''):
                digest.update(chunk)
        (package / 'data' / 'package_manifest.json').write_text(json.dumps({
            'target': args.platform, 'architecture': platform.machine() if args.platform == 'mac' else 'amd64',
            'database_sha256': digest.hexdigest(), 'dependencies': dependencies, 'datasets': manifests,
        }, indent=2) + '\n')
        with ZipFile(archive, 'w', ZIP_DEFLATED, compresslevel=6) as bundle:
            for file in sorted(package.rglob('*')):
                if file.is_symlink():
                    entry = ZipInfo(str(file.relative_to(stage)))
                    entry.create_system = 3
                    entry.external_attr = 0o120777 << 16
                    bundle.writestr(entry, os.readlink(file))
                elif file.is_file():
                    bundle.write(file, file.relative_to(stage))
    print(f'Client ZIP: {archive} ({archive.stat().st_size / 1024**2:.1f} MB)', flush=True)


if __name__ == '__main__':
    main()
