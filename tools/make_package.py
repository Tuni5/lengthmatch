"""Builds the zip for KiCad's Plugin and Content Manager ("Install from File...")."""
import json
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ['plugin.json', 'plugin.py', 'requirements.txt', 'LICENSE']


def main():
    with open(os.path.join(ROOT, 'metadata.json'), encoding='utf-8') as f:
        version = json.load(f)['versions'][0]['version']
    for folder in ('lengthmatch', 'icons'):
        FILES.extend(folder + '/' + n for n in sorted(os.listdir(os.path.join(ROOT, folder))) if n.endswith(('.py', '.html', '.json', '.png')))
    FILES.extend('lengthmatch/packages/' + n for n in sorted(os.listdir(os.path.join(ROOT, 'lengthmatch', 'packages'))) if n.endswith('.csv'))
    os.makedirs(os.path.join(ROOT, 'dist'), exist_ok=True)
    target = os.path.join(ROOT, 'dist', 'lengthmatch-%s.zip' % version)
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(ROOT, 'metadata.json'), 'metadata.json')
        z.write(os.path.join(ROOT, 'icons', 'package_64.png'), 'resources/icon.png')
        for name in FILES:
            z.write(os.path.join(ROOT, name), 'plugins/' + name)
    print(target)


if __name__ == '__main__':
    main()
