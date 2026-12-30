#!/usr/bin/env python3
"""Writes catalog.json from the media in the category folders. Makes no thumbnails and changes no media.

  build_catalog.py [REPO_DIR] [--base URL]

A folder at the top of the repository is a category when its name is lower case letters, digits and dashes and it
holds at least one valid file. A file that fails a check is left out and reported; the rest are still published.
Exit codes: 0 all good, 3 the catalog was written but some files were left out, 2 nothing was written."""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

SKIP = {'scripts', 'docs'}
CATEGORY = re.compile(r'^[a-z][a-z0-9-]{0,30}$')
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.(mp4|jpg|jpeg|png|webp)$')
MAX_VIDEO, MAX_IMAGE = 50 * 1000 * 1000, 15 * 1000 * 1000
MAX_ITEMS = 2000


class Rejected(Exception):
    pass


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def ffprobe(path, *extra):
    out = subprocess.run(['ffprobe', '-v', 'error', '-of', 'json', *extra, path], capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise Rejected('not a readable media file')
    return json.loads(out.stdout)


def moov_first(path):
    """True when the MP4 index comes before the picture data, so playback can start at once."""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        at = 0
        while at + 8 <= size:
            f.seek(at)
            head = f.read(16)
            length = int.from_bytes(head[:4], 'big')
            kind = head[4:8]
            if length == 1:
                length = int.from_bytes(head[8:16], 'big')
            if kind == b'moov':
                return True
            if kind == b'mdat' or length < 8:
                return False
            at += length
    return False


def describe(path, warnings):
    """What the app needs to know about one file, or Rejected with the reason."""
    ext = path.rsplit('.', 1)[1].lower()
    video = ext == 'mp4'
    size = os.path.getsize(path)
    if size > (MAX_VIDEO if video else MAX_IMAGE):
        raise Rejected('%.1f MB is over the %d MB limit' % (size / 1e6, (MAX_VIDEO if video else MAX_IMAGE) / 1e6))
    info = ffprobe(path, '-show_streams', '-show_format')
    stream = next((s for s in info.get('streams', []) if s.get('codec_type') == 'video'), None)
    if stream is None:
        raise Rejected('no picture in the file')
    width, height = int(stream.get('width', 0)), int(stream.get('height', 0))
    if not 1 <= width <= 4096 or not 1 <= height <= 4096:
        raise Rejected('unsupported size %dx%d' % (width, height))
    codec = stream.get('codec_name')
    entry = {'type': 'video' if video else 'image', 'width': width, 'height': height, 'codec': codec, 'bytes': size}
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    entry['sha256'] = digest.hexdigest()
    if not video:
        if codec not in ('mjpeg', 'png', 'webp'):
            raise Rejected('the content is %s, not a JPEG, PNG or WebP picture' % codec)
        return entry
    if codec != 'h264' or stream.get('pix_fmt') not in ('yuv420p', 'yuvj420p'):
        raise Rejected('videos must be H.264 4:2:0 (this one is %s %s)' % (codec, stream.get('pix_fmt')))
    if max(width, height) > 1920 or min(width, height) > 1088:
        raise Rejected('%dx%d is larger than 1920x1080' % (width, height))
    entry['duration'] = round(float(info['format'].get('duration', 0)), 2)
    if not 0 < entry['duration'] <= 120:
        raise Rejected('length %.0f s; 1 to 120 s is allowed' % entry['duration'])
    first = ffprobe(path, '-select_streams', 'v:0', '-show_packets', '-read_intervals', '%+#1')['packets'][0]
    # Where the first picture ends: the app fetches up to here to draw the preview in the gallery.
    entry['firstFrameBytes'] = int(first['pos']) + int(first['size'])
    if not moov_first(path):
        warnings.append('not "fast start": encode with -movflags +faststart for quicker previews')
    if any(s.get('codec_type') == 'audio' for s in info['streams']):
        warnings.append('has a sound track, which wallpapers never play; remove it with -an to save data')
    return entry


def title_of(name):
    stem = name.rsplit('.', 1)[0]
    stem = re.sub(r'^D5Ui-', '', stem)
    return re.sub(r'[-_.]+', ' ', stem).strip() or name


def build(repo, base, today):
    try:
        previous = read_json(os.path.join(repo, 'catalog.json'), {})
    except ValueError:
        previous = {}  # a damaged index is rebuilt from the files
    before = {item['path']: item for item in previous.get('items', [])}
    names = read_json(os.path.join(repo, 'categories.json'), {})
    titles = read_json(os.path.join(repo, 'titles.json'), {})
    items, categories, rejected, warned, seen = [], {}, [], [], set()
    for folder in sorted(os.listdir(repo)):
        root = os.path.join(repo, folder)
        if folder.startswith(('.', '_')) or folder in SKIP or not os.path.isdir(root):
            continue
        if not CATEGORY.match(folder):
            rejected.append((folder + '/', 'folder names use small letters, digits and dashes only'))
            continue
        for name in sorted(os.listdir(root)):
            path = '%s/%s' % (folder, name)
            full = os.path.join(root, name)
            if name.startswith('.') or name == 'README.md':
                continue
            try:
                if os.path.islink(full) or not os.path.isfile(full):
                    raise Rejected('only plain files are read (no sub-folders or links)')
                if not NAME.match(name):
                    raise Rejected('use English letters, digits, . _ - and end with .mp4 .jpg .jpeg .png or .webp')
                warnings = []
                entry = describe(full, warnings)
                ident = re.sub(r'[^a-z0-9/]+', '-', path.rsplit('.', 1)[0].lower()).strip('-')
                if ident in seen:
                    raise Rejected('another file here has the same name with a different ending')
                if len(items) >= MAX_ITEMS:
                    raise Rejected('the catalog holds at most %d files' % MAX_ITEMS)
                seen.add(ident)
                old = before.get(path)
                title = titles.get(path, {})
                entry.update(id=ident, file=name, path=path, url=base + path, category=folder,
                             title={'ar': title.get('ar') or title_of(name), 'en': title.get('en') or title_of(name)},
                             added=old['added'] if old else today,
                             updated=old['updated'] if old and old['sha256'] == entry['sha256'] else today)
                items.append(entry)
                warned += [(path, w) for w in warnings]
            except (Rejected, KeyError, IndexError, ValueError) as why:
                rejected.append((path, str(why) or 'unreadable'))
        if any(i['category'] == folder for i in items):
            label = names.get(folder, {})
            fallback = folder.replace('-', ' ').title()
            categories[folder] = {'id': folder, 'name': {'ar': label.get('ar') or fallback, 'en': label.get('en') or fallback},
                                  'order': int(label.get('order', 1000))}
    ordered = sorted(categories.values(), key=lambda c: (c['order'], c['id']))
    place = {c['id']: n for n, c in enumerate(ordered)}
    items.sort(key=lambda i: (place[i['category']], i['file']))
    catalog = {'version': 1, 'base': base, 'categories': ordered, 'items': items}
    return catalog, rejected, warned


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('repo', nargs='?', default='.')
    parser.add_argument('--base', default='https://raw.githubusercontent.com/%s/main/'
                        % os.environ.get('GITHUB_REPOSITORY', 'sadq199767/wallpapers-d5ui'))
    args = parser.parse_args()
    if not shutil.which('ffprobe'):
        print('ffprobe is missing; the last catalog is kept', file=sys.stderr)
        return 2
    try:
        catalog, rejected, warned = build(args.repo, args.base, datetime.date.today().isoformat())
    except Exception as why:  # any failure keeps the last good catalog
        print('catalog not rebuilt, the last one is kept: %s: %s' % (type(why).__name__, why), file=sys.stderr)
        return 2
    target = os.path.join(args.repo, 'catalog.json')
    with open(target + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(catalog, f, ensure_ascii=False, indent=1)
        f.write('\n')
    os.replace(target + '.tmp', target)
    print('%d wallpapers in %d categories' % (len(catalog['items']), len(catalog['categories'])))
    for path, why in warned:
        print('::warning file=%s::%s' % (path, why))
    for path, why in rejected:
        print('::error file=%s::left out: %s' % (path, why))
    return 3 if rejected else 0


if __name__ == '__main__':
    sys.exit(main())
