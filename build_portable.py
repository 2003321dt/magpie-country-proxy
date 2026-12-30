"""用标准库构建 Windows x64 版。构建缓存和发布文件分别放在 build/ 和 dist/。"""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'build/downloads'
DIST = ROOT / 'dist'
PYTHON = 'python-3.11.9-embed-amd64.zip'
CORES = {
    'Xray': ('XTLS/Xray-core', 'v26.12.22', 'Xray-windows-64.zip', 'xray.exe',
             '911102b2e68f91e38c44a54081657c25c586a1f4119a809b68e24c2e382a369d',
             'ed66ad438203b5a7b06e0b307b0edf273bef25c46e3e135c9459ce0accf81727'),
    'Mihomo': ('MetaCubeX/mihomo', 'v1.19.36', 'mihomo-windows-amd64-v1-v1.19.36.zip',
               'mihomo-windows-amd64-v1.exe',
               'a8d1ed596cf647bcc6075a4b277c75b5a11335e4c8d894efc3d663c412f99da1',
               'fad45cd58fb5f1633daada332d7441a2f8235f7ae0183261ca80acadd2297f1c'),
}
DIGESTS = {
    PYTHON: '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b',
    'psutil-5.9.8-cp37-abi3-win_amd64.whl': '8db4c1b57507eef143a15a6884ca10f7c73876cdf5d51e713151c1236a0e68cf',
    'pyyaml-6.0.3-cp311-cp311-win_amd64.whl': '9f3bfb4965eb874431221a3ff3fdcddc7e74e3b07799e0e84ca4a0f867d449bf',
    'pywin32-311-cp311-cp311-win_amd64.whl': '3ce80b34b22b17ccbd937a6e78e7225d80c52f5ab9940fe0506a1a16f3dab503',
}
FILES = (
    'LICENSE', 'README.md', 'requirements.txt', 'index.mjs', 'runtime.mjs', 'bindings.py', 'catalog.py', 'discovery.py',
    'dns_policy.py', 'manager.py', 'routes.py', 'page/boot.js', 'page/icon.svg', 'page/index.html',
    'ui/app.css', 'ui/app.js', 'ui/index.html', 'ui/brands/LICENSE',
    'docs/images/accounts.png', 'docs/images/routing.png', 'docs/images/nodes.png', 'docs/images/environment.png',
)
WIN32 = ('win32/win32api.pyd', 'win32/win32crypt.pyd', 'win32/lib/win32con.py',
         'pywin32_system32/pywintypes311.dll')


def download_url(name):
    package, version, *_ = name.split('-')
    if name == PYTHON:
        return f'https://www.python.org/ftp/python/{version}/{name}'
    with urllib.request.urlopen(f'https://pypi.org/pypi/{package}/{version}/json', timeout=30) as response:
        files = json.load(response)['urls']
    return next(item['url'] for item in files if item['filename'] == name
                and item['digests']['sha256'] == DIGESTS[name]
                and item['url'].startswith('https://files.pythonhosted.org/'))


def validated(name, digest, url=None):
    path = CACHE / name
    if path.exists():
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(url or download_url(name), timeout=90) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'{name} 的 SHA-256 校验失败，请检查下载来源或缓存')
    if not path.exists():
        path.write_bytes(data)
    return data


def core_files():
    for name, (repo, tag, asset, exe, digest, source_digest) in CORES.items():
        binary = asset if tag in asset else f'{Path(asset).stem}-{tag}.zip'
        data = validated(binary, digest, f'https://github.com/{repo}/releases/download/{tag}/{asset}')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            yield f'cores/{name.lower()}.exe', archive.read(exe)
        project = repo.split('/')[1]
        source = f'{project}-{tag}-source.zip'
        data = validated(source, source_digest, f'https://codeload.github.com/{repo}/zip/refs/tags/{tag}')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            yield f'licenses/{name}.txt', archive.read(f'{project}-{tag[1:]}/LICENSE')
        yield 'sources/' + source, data


def runtime_files(name, archive):
    if name == PYTHON:
        for path in archive.namelist():
            yield path, archive.read(path)
    elif name.startswith('pywin32-'):
        # 运行时只用这两个扩展。共用 DLL 放在解释器旁，不注册 COM 或系统 DLL。
        for path in WIN32:
            yield Path(path).name, archive.read(path)
        yield 'licenses/pywin32.txt', archive.read('win32/license.txt')
    else:
        module = 'yaml' if name.startswith('pyyaml-') else 'psutil'
        for path in archive.namelist():
            if path.startswith(module + '/') and path.count('/') == 1 and path.endswith(('.py', '.pyd')):
                yield path, archive.read(path)
        license_file = next(p for p in archive.namelist() if p.endswith('/LICENSE'))
        yield 'licenses/' + name.split('-')[0] + '.txt', archive.read(license_file)


def build():
    requirements = (ROOT / 'requirements.txt').read_text('utf-8').lower().splitlines()
    locked = ['=='.join(name.split('-')[:2]) for name in DIGESTS if name.endswith('.whl')]
    if sorted(locked) != sorted(requirements):
        raise ValueError('请同步 requirements.txt 和 build_portable.py 中的依赖版本与校验值')
    manifest = json.loads((ROOT / 'package.json').read_bytes())
    manifest['portable'] = True
    manifest['coreVersions'] = {name: spec[1] for name, spec in CORES.items()}
    icons = subprocess.check_output(['git', 'ls-files', '--', 'ui/brands/*.svg'], cwd=ROOT, text=True).splitlines()
    if not icons:
        raise ValueError('缺少仓库中的供应商图标')
    CACHE.mkdir(exist_ok=True, parents=True)
    DIST.mkdir(exist_ok=True)
    target = DIST / f"magpie-country-proxy-v{manifest['version']}-windows-x64.zip"
    with tempfile.TemporaryDirectory(dir=CACHE.parent) as work:
        result = Path(work) / target.name
        with zipfile.ZipFile(result, 'w') as out:
            def add(path, data):
                # 固定时间戳，避免把工作区元数据带入发行包。
                info = zipfile.ZipInfo('magpie-country-proxy/' + path)
                info.create_system = 0
                out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)

            add('package.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8') + b'\n')
            for path in (*FILES, *icons):
                add(path, (ROOT / path).read_bytes())
            for name, digest in DIGESTS.items():
                with zipfile.ZipFile(io.BytesIO(validated(name, digest))) as archive:
                    for path, data in runtime_files(name, archive):
                        add('runtime/' + path, data)
            for path, data in core_files():
                add('runtime/' + path, data)
        digest = hashlib.sha256(result.read_bytes()).hexdigest()
        result.replace(target)
    target.with_suffix('.zip.sha256').write_bytes(f'{digest}  {target.name}\n'.encode('ascii'))
    print(target, digest)


if __name__ == '__main__':
    build()
