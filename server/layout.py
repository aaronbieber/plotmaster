"""Tile one drawing on a sheet, gathering each layer from every copy into a single layer.

Pure SVG work (lxml only). The source file is never changed.
"""
import copy
import re

from lxml import etree

NS_I = 'http://www.inkscape.org/namespaces/inkscape'
SVG = 'http://www.w3.org/2000/svg'
LAB = '{%s}label' % NS_I
GM = '{%s}groupmode' % NS_I
DRAWABLE = {'path', 'line', 'rect', 'circle', 'ellipse', 'polyline', 'polygon', 'use', 'image', 'text'}
DROP = {'defs', 'metadata', 'namedview', 'title', 'desc'}


def _local(e):
    return etree.QName(e).localname if isinstance(e.tag, str) else ''


def tile_rects(w, h, lay):
    """[(x, y, width, height)] in mm for each copy, filled row by row. w, h: size of the source page."""
    if lay['rotate']:
        w, h = h, w
    out = []
    for n in range(lay['copies']):
        r, c = divmod(n, lay['cols'])
        out.append((lay['margin'] + c * (w + lay['gap']), lay['margin'] + r * (h + lay['gap']), w, h))
    return out


def loose_art(root, layer_elements):
    """True if something drawable sits outside every layer (it would be plotted with every pen)."""
    inside = set(layer_elements)

    def walk(e):
        if e in inside or _local(e) in DROP:
            return False
        if _local(e) == 'g' and 'page bounds' in (e.get(LAB) or '').lower():
            return False
        if _local(e) in DRAWABLE:
            return True
        return any(walk(c) for c in e)

    return any(walk(c) for c in root)


def _layer_copy(root, find_layers, key):
    """A copy of the drawing holding only layer `key`, with the layer markers and ids removed."""
    c = copy.deepcopy(root)
    kind, layers = find_layers(c)
    if kind != 'none':
        for k, groups in layers.items():
            if k != key:
                for g in groups:
                    g.getparent().remove(g)
        for g in layers[key]:
            style = [p for p in (g.get('style') or '').split(';')
                     if p.strip() and not p.replace(' ', '').startswith('display:')]
            g.set('style', ';'.join(style))
            g.attrib.pop('display', None)
    for e in list(c.iter()):
        if not isinstance(e.tag, str):
            continue
        if _local(e) in DROP or (_local(e) == 'g' and 'page bounds' in (e.get(LAB) or '').lower()):
            if e.getparent() is not None:
                e.getparent().remove(e)
            continue
        for a in (LAB, GM, 'id'):
            e.attrib.pop(a, None)
    return c


def build(root, find_layers, page, lay, tiled, sheet):
    """Return the prepared <svg> root.

    root: the parsed source; find_layers: the server's layer_groups; page: (width_mm, height_mm, mm per unit).
    sheet: (width, height) mm of the tiled page, landscape, so the engine does not turn it. With tiled false the page keeps its size and only the layers are regrouped (for vpype).
    """
    w, h, scale = page
    if not (w > 0 and h > 0):
        raise ValueError('the drawing has no page size')
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    W, H = sheet if tiled else (w, h)
    out = etree.Element('{%s}svg' % SVG, nsmap={None: SVG, 'inkscape': NS_I})
    out.set('width', '%gmm' % W)
    out.set('height', '%gmm' % H)
    out.set('viewBox', '0 0 %g %g' % (W, H))
    for d in root:
        if _local(d) in ('defs', 'style'):
            out.append(copy.deepcopy(d))
    rects = tile_rects(w, h, lay) if tiled else [(0.0, 0.0, w, h)]
    kind, layers = find_layers(root)
    keys = list(layers)
    for i, key in enumerate(keys):
        label = key if kind == 'label' else str(i + 1)
        g = etree.SubElement(out, '{%s}g' % SVG)
        g.set(GM, 'layer')
        g.set(LAB, label)
        g.set('id', 'layer%s' % label)
        src = _layer_copy(root, find_layers, key)
        for x, y, _, th in rects:
            tile = etree.SubElement(g, '{%s}g' % SVG)
            tf = 'translate(%.4f,%.4f)' % (x, y)
            if tiled and lay['rotate']:
                tf += ' translate(%.4f,0) rotate(90)' % rects[0][2]
            tf += ' scale(%.8f) translate(%.4f,%.4f)' % (scale, -minx, -miny)
            tile.set('transform', tf)
            for a in ('style', 'fill', 'stroke', 'stroke-width'):
                if root.get(a):
                    tile.set(a, root.get(a))
            for child in src:
                tile.append(copy.deepcopy(child))
    return out


# ---- where the pen first touches and last lifts, for the preview
TOKEN = re.compile(r'([MmLlHhVvCcSsQqTtAaZz])|([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)')
NARGS = {'M': 2, 'L': 2, 'H': 1, 'V': 1, 'C': 6, 'S': 4, 'Q': 4, 'T': 2, 'A': 7, 'Z': 0}


def path_ends(d):
    """(first, last) points of what path data draws, or None if it draws nothing."""
    pos, i, cmd = 0, 0, None
    x = y = x0 = y0 = 0.0
    first = last = None

    def number(flag):
        nonlocal pos
        while pos < len(d) and d[pos] in ' ,\t\r\n':
            pos += 1
        if flag:                      # arc flags may be written with nothing between them
            v = d[pos:pos + 1]
            if v not in ('0', '1'):
                return None
            pos += 1
            return float(v)
        m = TOKEN.match(d, pos)
        if not m or not m.group(2):
            return None
        pos = m.end()
        return float(m.group(2))

    while True:
        while pos < len(d) and d[pos] in ' ,\t\r\n':
            pos += 1
        m = TOKEN.match(d, pos)
        if m and m.group(1):
            cmd, pos = m.group(1), m.end()
        elif not m or cmd is None or cmd in 'Zz':
            break
        up = cmd.upper()
        a = [number(up == 'A' and k in (3, 4)) for k in range(NARGS[up])]
        if None in a:
            break
        rel = cmd.islower()
        sx, sy = x, y
        if up == 'Z':
            x, y = x0, y0
        elif up == 'H':
            x = a[0] + (x if rel else 0)
        elif up == 'V':
            y = a[0] + (y if rel else 0)
        else:
            x, y = a[-2] + (x if rel else 0), a[-1] + (y if rel else 0)
        if up == 'M':
            x0, y0 = x, y
            cmd = 'l' if rel else 'L'          # further pairs are lines
            continue
        first = first or (sx, sy)
        last = (x, y)
    return (first, last) if first else None


def _num(e, k):
    m = re.match(r'\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?', e.get(k) or '')
    return float(m.group(0)) if m else 0.0


def _ends_of(e):
    """(first, last) of one element in its own units, started where the engine starts it."""
    tag = _local(e)
    if tag == 'path':
        return path_ends(e.get('d') or '')
    if tag == 'line':
        return (_num(e, 'x1'), _num(e, 'y1')), (_num(e, 'x2'), _num(e, 'y2'))
    if tag in ('polyline', 'polygon'):
        v = [float(n) for n in re.findall(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?', e.get('points') or '')]
        if len(v) < 4:
            return None
        first = (v[0], v[1])
        return first, first if tag == 'polygon' else (v[len(v) // 2 * 2 - 2], v[len(v) // 2 * 2 - 1])
    if tag == 'rect' and _num(e, 'width') and _num(e, 'height'):
        p = (_num(e, 'x') + _num(e, 'rx'), _num(e, 'y'))
        return p, p
    if tag in ('circle', 'ellipse'):
        r = _num(e, 'r' if tag == 'circle' else 'rx')
        if r:
            p = (_num(e, 'cx') - r, _num(e, 'cy'))
            return p, p
    return None


def stroke_ends(root, parse_tf, mat_mul):
    """(first, last) pen-down points of the visible drawing in document order (the order it is plotted), or None."""
    found = []

    def walk(e, M, visible):
        if not isinstance(e.tag, str) or _local(e) in DROP:
            return
        style = dict(p.split(':', 1) for p in (e.get('style') or '').replace(' ', '').split(';') if ':' in p)
        if style.get('display', e.get('display')) == 'none':
            return
        v = style.get('visibility', e.get('visibility'))
        if v not in (None, 'inherit'):
            visible = v == 'visible'
        M = mat_mul(M, parse_tf(e.get('transform')))
        ends = _ends_of(e) if visible else None
        if ends:
            pts = [(M[0] * x + M[2] * y + M[4], M[1] * x + M[3] * y + M[5]) for x, y in ends]
            if found:
                found[1:] = [pts[1]]
            else:
                found.extend(pts)
        for c in e:
            walk(c, M, visible)

    walk(root, [1, 0, 0, 1, 0, 0], True)
    return tuple(found) if found else None
