#!/usr/bin/env python3
"""Writes catalog.json from the media in the category folders. Makes no thumbnails.

Every file whose name starts with D5Ui is published. The app reads only plain names, so one with spaces, brackets or
Arabic letters is renamed first, and one outside a category folder is moved into one (OTHER when none fits). A video
the app cannot use (other container or codec, too large) is re-encoded; one it can use is never touched.

  build_catalog.py [REPO_DIR] [--base URL]

A folder at the top of the repository is a category when its name is lower case letters, digits and dashes and it
holds at least one valid file. A file that fails a check is left out and reported; the rest are still published.
Light&Dark is not a category: it holds one picture twice, as D5Ui-NAME-light and D5Ui-NAME-dark. The two are listed
together under "pairs", which older versions of the app do not read.

Exit codes: 0 all good, 3 the catalog was written but some files were left out, 2 nothing was written."""
import argparse
import collections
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
PLAIN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.[a-z0-9]+$')
VIDEOS = ('mp4', 'mov', 'm4v', 'mkv', 'webm', 'avi')
MAX_SECONDS = 120
MAX_VIDEO, MAX_IMAGE = 50 * 1000 * 1000, 15 * 1000 * 1000
MAX_ITEMS = 2000
MEDIA = re.compile(r'\.(%s|jpg|jpeg|png|webp)$' % '|'.join(VIDEOS), re.IGNORECASE)
PREFIX = re.compile(r'^d5ui[-_. ]*', re.IGNORECASE)
OTHER = 'other'
PAIRS = 'Light&Dark'
HALF = re.compile(r'^d5ui[-_. ]+(.+?)[-_. ]+(light|dark)\.(jpg|jpeg|png|webp)$', re.IGNORECASE)
MAX_PAIRS = 500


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
    entry['duration'] = round(float(info['format'].get('duration', 0)), 2)
    if not 0 < entry['duration'] <= MAX_SECONDS:
        raise Rejected('length %.0f s; 1 to %d s is allowed' % (entry['duration'], MAX_SECONDS))
    if codec != 'h264' or stream.get('pix_fmt') not in ('yuv420p', 'yuvj420p'):
        raise Rejected('videos must be H.264 4:2:0 (this one is %s %s)' % (codec, stream.get('pix_fmt')))
    if max(width, height) > 1920 or min(width, height) > 1088:
        raise Rejected('%dx%d is larger than 1920x1080' % (width, height))
    first = ffprobe(path, '-select_streams', 'v:0', '-show_packets', '-read_intervals', '%+#1')['packets'][0]
    # Where the first picture ends: the app fetches up to here to draw the preview in the gallery.
    entry['firstFrameBytes'] = int(first['pos']) + int(first['size'])
    if not moov_first(path):
        warnings.append('not "fast start": encode with -movflags +faststart for quicker previews')
    if any(s.get('codec_type') == 'audio' for s in info['streams']):
        warnings.append('has a sound track, which wallpapers never play; remove it with -an to save data')
    return entry


def plain(text, limit):
    """English letters, digits, . _ - only: what the app accepts in a path."""
    return re.sub(r'-{2,}', '-', re.sub(r'[^A-Za-z0-9._-]+', '-', text))[:limit].strip('-._')


def ident_of(path):
    return re.sub(r'[^a-z0-9/]+', '-', path.rsplit('.', 1)[0].lower()).strip('-')


def media_files(repo):
    """(path, top folder or '', name) of every media file, at any depth."""
    for where, folders, files in os.walk(repo):
        inside = os.path.relpath(where, repo)
        top = '' if inside == '.' else inside.split(os.sep)[0]
        folders[:] = sorted(f for f in folders if not f.startswith(('.', '_')) and not (where == repo and f in SKIP))
        for name in sorted(files):
            full = os.path.join(where, name)
            if MEDIA.search(name) and not name.startswith('.') and not os.path.islink(full):
                yield os.path.relpath(full, repo).replace(os.sep, '/'), top, name


def write_titles(repo, titles):
    rows = ('  %s: %s' % (json.dumps(k, ensure_ascii=False), json.dumps(v, ensure_ascii=False))
            for k, v in titles.items())
    with open(os.path.join(repo, 'titles.json'), 'w', encoding='utf-8') as f:
        f.write('{\n%s\n}\n' % ',\n'.join(rows))


def convert(repo):
    """Re-encodes each D5Ui video the app cannot use into an MP4 it can. One longer than MAX_SECONDS, or unreadable,
    is left for build() to report: cutting it would change the wallpaper."""
    titles = read_json(os.path.join(repo, 'titles.json'), {})
    changed, done = False, []
    for path, top, name in list(media_files(repo)):
        stem, ext = path.rsplit('.', 1)
        if not top or top == PAIRS or ext not in VIDEOS or not PREFIX.match(name):
            continue
        full = os.path.join(repo, path)
        try:
            info = ffprobe(full, '-show_streams', '-show_format')
            stream = next(s for s in info['streams'] if s.get('codec_type') == 'video')
            seconds = float(info['format']['duration'])
            fits = (ext == 'mp4' and stream['codec_name'] == 'h264' and stream.get('pix_fmt') in ('yuv420p', 'yuvj420p')
                    and max(stream['width'], stream['height']) <= 1920 and min(stream['width'], stream['height']) <= 1088
                    and os.path.getsize(full) <= MAX_VIDEO)
        except (Rejected, StopIteration, KeyError, ValueError, subprocess.TimeoutExpired):
            continue
        if fits or not 0 < seconds <= MAX_SECONDS:
            continue
        target = stem + '.mp4'
        if target != path and os.path.exists(os.path.join(repo, target)):
            continue  # never write over another file
        rate = min(8_000_000, int(MAX_VIDEO * 8 * 0.9 / seconds))  # also keeps a long video under the size limit
        work = os.path.join(repo, top, '.converting.mp4')  # names starting with a dot are never listed
        code = subprocess.run([
            'ffmpeg', '-y', '-v', 'error', '-i', full, '-map', '0:v:0', '-an', '-map_metadata', '-1', '-vf',
            "scale=w='min(iw,if(gt(iw,ih),1920,1080))':h='min(ih,if(gt(iw,ih),1080,1920))'"
            ':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p', '-fpsmax', '30',
            '-c:v', 'libx264', '-profile:v', 'main', '-crf', '21', '-maxrate', str(rate), '-bufsize', str(2 * rate),
            '-movflags', '+faststart', work]).returncode
        if code:
            if os.path.exists(work):
                os.remove(work)
            continue
        os.remove(full)
        os.replace(work, os.path.join(repo, target))
        done.append((path, target))
        if path in titles and path != target:
            titles[target] = titles.pop(path)
            changed = True
    if changed:
        write_titles(repo, titles)
    return done


def tidy(repo):
    """Gives every D5Ui file a place and name the app accepts. The name it had stays as its title."""
    titles_file = os.path.join(repo, 'titles.json')
    titles = read_json(titles_file, {})
    found = list(media_files(repo))
    taken = collections.Counter(ident_of(path) for path, _, _ in found)
    try:
        published = {item['path'] for item in read_json(os.path.join(repo, 'catalog.json'), {}).get('items', [])}
    except ValueError:
        published = set()
    changed, moved = False, []
    for path, top, name in found:
        if top == PAIRS or path in published or not PREFIX.match(name):
            continue
        category = top if CATEGORY.match(top) else plain(top.lower(), 31)
        if not CATEGORY.match(category) or category in SKIP:
            category = OTHER
        if PLAIN.match(name) and path == '%s/%s' % (category, name) and taken[ident_of(path)] == 1:
            continue
        stem, ext = name.rsplit('.', 1)
        rest = PREFIX.sub('', stem).strip(' -_.')
        base = plain(rest, 70)
        if not base:
            with open(os.path.join(repo, path), 'rb') as f:
                base = hashlib.sha256(f.read()).hexdigest()[:8]
        taken[ident_of(path)] -= 1  # its own name does not block it; every other file's does
        target, number = '%s/D5Ui-%s.%s' % (category, base, ext.lower()), 1
        while taken[ident_of(target)] > 0:
            number += 1
            target = '%s/D5Ui-%s-%d.%s' % (category, base, number, ext.lower())
        taken[ident_of(target)] += 1
        os.makedirs(os.path.join(repo, category), exist_ok=True)
        os.replace(os.path.join(repo, path), os.path.join(repo, target))
        moved.append((path, target))
        title = titles.pop(path, None)
        if title is None and rest and rest != title_of(target.split('/')[1]):
            title = {'ar': rest, 'en': rest}
        if title is not None:
            titles[target] = title
            changed = True
    if changed:
        write_titles(repo, titles)
    for path, _ in moved:  # folders the move left empty
        folder = os.path.dirname(path)
        while folder and os.path.isdir(os.path.join(repo, folder)) and not os.listdir(os.path.join(repo, folder)):
            os.rmdir(os.path.join(repo, folder))
            folder = os.path.dirname(folder)
    return moved


def tidy_pairs(repo):
    """Renames pair pictures whose names the app cannot read. Both halves get the same new name, and the name they
    had stays as the pair's title."""
    root = os.path.join(repo, PAIRS)
    if not os.path.isdir(root):
        return []
    groups, taken = collections.defaultdict(list), set()
    for name in sorted(os.listdir(root)):
        match = HALF.match(name)
        if match and os.path.isfile(os.path.join(root, name)):
            stem = match.group(1)
            if plain(stem, 60) == stem:
                taken.add(stem.lower())
            groups[stem].append((name, match.group(2).lower(), match.group(3).lower()))
    titles = read_json(os.path.join(repo, 'titles.json'), {})
    changed, moved = False, []
    for stem, files in sorted(groups.items()):
        if plain(stem, 60) == stem:
            continue
        base = plain(stem, 60) or hashlib.sha256(stem.encode('utf-8')).hexdigest()[:8]
        fresh, number = base, 1
        while fresh.lower() in taken:
            number += 1
            fresh = '%s-%d' % (base, number)
        taken.add(fresh.lower())
        for name, mode, ext in files:
            target = 'D5Ui-%s-%s.%s' % (fresh, mode, ext)
            if os.path.exists(os.path.join(root, target)):
                continue  # never write over another file
            os.replace(os.path.join(root, name), os.path.join(root, target))
            moved.append(('%s/%s' % (PAIRS, name), '%s/%s' % (PAIRS, target)))
        key = '%s/D5Ui-%s' % (PAIRS, fresh)
        if key not in titles:
            titles[key] = titles.pop('%s/D5Ui-%s' % (PAIRS, stem), {'ar': stem, 'en': stem})
            changed = True
    if changed:
        write_titles(repo, titles)
    return moved


def build_pairs(repo, base, today, previous, titles, rejected, warned):
    """The pictures of Light&Dark, two by two. One without its partner waits, and is reported."""
    root = os.path.join(repo, PAIRS)
    if not os.path.isdir(root):
        return []
    groups = collections.defaultdict(dict)
    for name in sorted(os.listdir(root)):
        path = '%s/%s' % (PAIRS, name)
        full = os.path.join(root, name)
        if name.startswith('.') or name == 'README.md':
            continue
        try:
            if os.path.islink(full) or not os.path.isfile(full):
                raise Rejected('only plain files are read (no sub-folders or links)')
            match = HALF.match(name)
            if not match or not NAME.match(name):
                raise Rejected('name the two pictures D5Ui-NAME-light and D5Ui-NAME-dark (.jpg .jpeg .png .webp)')
            stem, mode = match.group(1), match.group(2).lower()
            if mode in groups[stem.lower()]:
                raise Rejected('there is already a %s picture with this name' % mode)
            warnings = []
            entry = describe(full, warnings)
            entry.update(file=name, path=path, url=base + path)
            groups[stem.lower()][mode] = (stem, entry)
            warned += [(path, w) for w in warnings]
        except (Rejected, KeyError, IndexError, ValueError) as why:
            rejected.append((path, str(why) or 'unreadable'))
    pairs = []
    for key, found in sorted(groups.items()):
        if len(found) < 2:
            for mode, (_, entry) in found.items():
                rejected.append((entry['path'], 'waiting for its -%s picture' % ('dark' if mode == 'light' else 'light')))
            continue
        if len(pairs) >= MAX_PAIRS:
            rejected.append((found['light'][1]['path'], 'the catalog holds at most %d pairs' % MAX_PAIRS))
            continue
        stem, light, dark = found['light'][0], found['light'][1], found['dark'][1]
        if light['sha256'] == dark['sha256']:
            warned.append((dark['path'], 'the light and the dark picture are the same file'))
        if (light['width'], light['height']) != (dark['width'], dark['height']):
            warned.append((dark['path'], 'not the same size as its light picture'))
        ident = ident_of('light-dark/D5Ui-' + stem)
        said = titles.get('%s/D5Ui-%s' % (PAIRS, stem), {})
        title = {'ar': said.get('ar') or title_of(stem + '.x'), 'en': said.get('en') or title_of(stem + '.x')}
        light['title'] = dark['title'] = title
        old = previous.get(ident)
        same = old and old['light']['sha256'] == light['sha256'] and old['dark']['sha256'] == dark['sha256']
        pairs.append({'id': ident, 'title': title, 'light': light, 'dark': dark,
                      'added': old['added'] if old else today, 'updated': old['updated'] if same else today})
    return pairs


def title_of(name):
    stem = name.rsplit('.', 1)[0]
    stem = PREFIX.sub('', stem)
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
        if folder.startswith(('.', '_')) or folder in SKIP or folder == PAIRS or not os.path.isdir(root):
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
                if not PREFIX.match(name):
                    raise Rejected('the name must start with D5Ui')
                if name.rsplit('.', 1)[-1].lower() in VIDEOS and not name.endswith('.mp4'):
                    raise Rejected('could not be converted: unreadable, or longer than %d s' % MAX_SECONDS)
                if not NAME.match(name):
                    raise Rejected('end the name with .mp4 .jpg .jpeg .png or .webp')
                warnings = []
                entry = describe(full, warnings)
                ident = ident_of(path)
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
    held = {pair['id']: pair for pair in previous.get('pairs', [])}
    pairs = build_pairs(repo, base, today, held, titles, rejected, warned)
    if pairs:
        catalog['pairs'] = pairs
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
        for old_path, new_path in tidy(args.repo):
            print('renamed: %s -> %s' % (old_path, new_path))
        for old_path, new_path in tidy_pairs(args.repo):
            print('renamed: %s -> %s' % (old_path, new_path))
        for old_path, new_path in convert(args.repo):
            print('converted: %s -> %s' % (old_path, new_path))
        catalog, rejected, warned = build(args.repo, args.base, datetime.date.today().isoformat())
    except Exception as why:  # any failure keeps the last good catalog
        print('catalog not rebuilt, the last one is kept: %s: %s' % (type(why).__name__, why), file=sys.stderr)
        return 2
    target = os.path.join(args.repo, 'catalog.json')
    with open(target + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(catalog, f, ensure_ascii=False, indent=1)
        f.write('\n')
    os.replace(target + '.tmp', target)
    print('%d wallpapers in %d categories, %d light and dark pairs'
          % (len(catalog['items']), len(catalog['categories']), len(catalog.get('pairs', []))))
    for path, why in warned:
        print('::warning file=%s::%s' % (path, why))
    for path, why in rejected:
        print('::error file=%s::left out: %s' % (path, why))
    return 3 if rejected else 0


if __name__ == '__main__':
    sys.exit(main())
