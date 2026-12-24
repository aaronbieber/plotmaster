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
SHEET_W, SHEET_H = 420.0, 297.0     # A3 landscape: page mm are then machine mm (the engine rotates portrait pages)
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


def build(root, find_layers, page, lay, tiled):
    """Return the prepared <svg> root.

    root: the parsed source; find_layers: the server's layer_groups; page: (width_mm, height_mm, mm per unit).
    With tiled false the page keeps its size and only the layers are regrouped (for vpype).
    """
    w, h, scale = page
    if not (w > 0 and h > 0):
        raise ValueError('the drawing has no page size')
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    W, H = (SHEET_W, SHEET_H) if tiled else (w, h)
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
