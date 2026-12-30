"""从发行包运行回归测试。需要 Windows x64，不依赖构建机的 Python 包。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent


def verify():
    version = json.loads((ROOT / 'package.json').read_bytes())['version']
    archive = ROOT / 'dist' / f'magpie-country-proxy-v{version}-windows-x64.zip'
    checksum = archive.with_suffix('.zip.sha256').read_text('ascii').strip()
    assert checksum == hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name
    with tempfile.TemporaryDirectory(dir=ROOT / 'build', prefix='免安装 测试 ') as directory:
        with zipfile.ZipFile(archive) as z:
            assert len(set(z.namelist())) == len(z.namelist())
            for name in z.namelist():
                assert name.startswith('magpie-country-proxy/')
                path = name.split('/', 1)[1].lower()
                assert not path.startswith(('local/', 'country-proxy/', '.git/', 'page/manager-ready-'))
                assert path == 'package.json' or not path.endswith(('.json', '.db', '.yaml', '.yml', '.dpapi'))
                assert not path.endswith('.exe') or path in ('runtime/python.exe', 'runtime/pythonw.exe')
            z.extractall(directory)
        plugin = Path(directory) / 'magpie-country-proxy'
        manifest = json.loads((plugin / 'package.json').read_bytes())
        assert manifest['portable'] is True and manifest['version'] == version
        assert (plugin / 'runtime/pythonw.exe').is_file()
        system = Path(os.environ['SystemRoot'])
        env = dict(os.environ, PATH=os.pathsep.join(map(str, (system / 'System32', system))),
                   PYTHONPATH=directory, PYTHONHOME=directory, TEMP=directory, TMP=directory)
        assert not shutil.which('python.exe', path=env['PATH'])
        # 测试文件单独复制到解压目录，避免从源码仓库导入待测模块。
        shutil.copyfile(ROOT / 'test_manager.py', plugin / 'test_manager.py')
        subprocess.run([str(plugin / 'runtime/python.exe'), '-I', '-B', '-X', 'utf8', '-c', """
from pathlib import Path
import sys, unittest
root = Path.cwd()
assert sys.flags.isolated and sys.flags.no_site
assert all(Path(entry).is_relative_to(root / 'runtime') for entry in sys.path)
sys.path.insert(0, str(root))
import manager, psutil, yaml, win32api, win32crypt
for module in (psutil, yaml, win32api, win32crypt):
    assert Path(module.__file__).is_relative_to(root / 'runtime')
print('Windows x64', manager.VERSION, 'Python', sys.version.split()[0])
unittest.main(module='test_manager')
"""], cwd=plugin, env=env, check=True, timeout=120)


if __name__ == '__main__':
    verify()
