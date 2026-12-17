"""Trace the one-line kingfisher bitmap into ONE continuous vector stroke.

Input : Images/Icons/Logo-oneline-source.webp  (white monoline on navy, 1254x1254)
Output: Images/Icons/Logo-oneline.svg          (single open <path>, round caps/joins)
        preview/oneline-trace.png               (review sheet)
        preview/oneline-draw.mp4                (draw-on animation)

Pipeline: threshold -> skeleton -> graph (ends, junctions, centreline edges) -> clean
(drop skeleton junk, turn spur stubs at acute V tips into hairpins, merge the
two 3-way nodes of each X into one 4-way crossing) -> apply the manual edits
below -> pair branches at every node (straight through at crossings) and search
for the cheapest pairing that gives ONE trail -> assemble the polyline (trim
junction blobs, bridge with Hermite curves, sharp tips as corners) -> fit cubic
Beziers -> SVG.  Deterministic: no randomness anywhere.

Run:  .venv/bin/python trace_oneline.py
"""
import io
import itertools
import math
import subprocess
from pathlib import Path

import numpy as np
import resvg_py
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as ndi
from skimage.morphology import skeletonize

HERE = Path(__file__).resolve().parents[2]
SRC = HERE / "Images/Icons/Logo-oneline-source.webp"
OUT_SVG = HERE / "Images/Icons/Logo-oneline.svg"
OUT_PNG = HERE / "preview/oneline-trace.png"
OUT_MP4 = HERE / "preview/oneline-draw.mp4"
FONT = HERE / "Fonts/Outfit/Outfit-VariableFont_wght.ttf"
FFMPEG = "/opt/homebrew/bin/ffmpeg"

# ---------------------------------------------------------------- tunables
THRESH = 128            # grey level separating white stroke from navy
VIEW = 1080             # output viewBox is 0 0 VIEW VIEW (uniform scale of the source frame)
JUNK_SPUR = 13          # skeleton spurs shorter than this (px) are noise
HAIRPIN_SPUR_MAX = 75   # spurs up to this length at an acute V are hairpin tips, not ends
HAIRPIN_V_ANGLE = 125   # both arms must leave >= this many degrees away from the spur
CROSS_MERGE = 35        # two 3-way nodes closer than this (px) along an edge = one X crossing
TRIM = 18               # px cut off edges at junctions before bridging (skeleton blob)
FIT_ERROR = 1.2         # max Bezier fit error, source px
CORNER_ANGLE = 60       # turning angle (deg over +-CORNER_WIN px) that marks a sharp corner
CORNER_WIN = 8
SHARPEN_MAX = 8         # rebuild a skeleton-rounded corner only if its true apex is within this (px)
END_OVERRUN = True      # True: the last edge bridges the end junction like a normal crossing and stops
                        # exactly where the through-line drawn at the start resumes (hidden end)

# ------------------------------------------------------- manual decisions
# All coordinates are approximate source-pixel positions (x, y); the code snaps
# each to the nearest skeleton graph node.
# Path start and end.  The start is the inner free tip of the small rear wing.
# The end is hidden inside the T-junction where the rear wing meets the back
# line: the last stretch of back line arrives there and stops under the stroke
# that was drawn through it at the start, so no cap shows.
START_NODE = (458, 471)
END_NODE = (634, 599)
# Edit 1 and 2: a free end that hangs off a junction becomes a hairpin.  The pen
# runs out to the tip along the stub and comes straight back, the two passes
# converging at the tip (offset by the measured extra stroke width).
# (junction, tip)
HAIRPIN_BRIDGES = [
    ((283, 552), (359, 580)),   # 1: feather tip inside the main wing
    ((886, 664), (900, 678)),   # 2: end of the eye curl / front of the crest's lower line
]
# Edit 3: new short connector between two T-junctions.  'from' is a point on the
# branch the connector continues at node a; 'into' a point on the branch it
# continues into at node b.  Tangents follow those branches.
CONNECTORS = [
    dict(a=(969, 733), b=(899, 761), a_from=(978, 650), b_into=(820, 765),
         label="throat line, head outline -> belly"),
]
LONG_HAIRPIN = "measured"  # passes offset by the measured extra width ("measured"), a linear taper ("taper"), or near-straight chords ("chord")
STROKE_WIDTH = None     # svg units; None = fit to the source (best IoU)

# ------------------------------------------------------------- variants
# A : the full drawing as one stroke (edits 1-3 above), ends hidden in the rear-wing T.
# B*: the stroke ends at the beak.  Removing the back line from the rear-wing T to
#     the head crossing (the "return" of variant A) makes that T a pass-through;
#     with the jaw line also removed the only odd nodes left are the start and the
#     belly/lower-beak junction, so the beak can be drawn last:
#  B2: beak kept as a dagger: top edge out, sharp turn at the tip, bottom edge
#      back, END hidden where the lower beak meets the belly.
#  B1: beak as a single line (lower beak edge removed too), END at the tip itself.
# REMOVE lists one point on each source segment that is dropped (snaps to the
# nearest skeleton edge).  END_BRANCH: a point on the edge the path must arrive by.
VARIANTS = {
    "A": dict(START_NODE=START_NODE, END_NODE=END_NODE, CONNECTORS=CONNECTORS, REMOVE=[],
              END_BRANCH=None, BEAK_SINGLE_LINE=False,
              OUT_SVG=HERE / "Images/Icons/Logo-oneline.svg", OUT_MP4=HERE / "preview/oneline-draw.mp4",
              OUT_LOG=HERE / "preview/oneline-trace.log", PREVIEW=True),
    "B2": dict(START_NODE=START_NODE, END_NODE=(899, 762), CONNECTORS=[],
               REMOVE=[(760, 652), (935, 737)],          # back line T->head, jaw line
               END_BRANCH=(1010, 840), BEAK_SINGLE_LINE=False,
               OUT_SVG=HERE / "Images/Icons/Logo-oneline-b.svg", OUT_MP4=HERE / "preview/oneline-draw-b.mp4",
               OUT_LOG=HERE / "preview/oneline-b.log", PREVIEW=False),
    "B1": dict(START_NODE=START_NODE, END_NODE=(1142, 952), CONNECTORS=[],
               REMOVE=[(760, 652), (935, 737), (1010, 840)],   # + lower beak edge
               END_BRANCH=None, BEAK_SINGLE_LINE=True,
               OUT_SVG=HERE / "preview/oneline-b1.svg", OUT_MP4=HERE / "preview/oneline-draw-b1.mp4",
               OUT_LOG=HERE / "preview/oneline-b1.log", PREVIEW=False),
}
VARIANT = "A"           # default when run without arguments
DEFAULT_B = "B2"        # the B written to Images/Icons/Logo-oneline-b.svg
OUT_VARIANTS = HERE / "preview/oneline-variants.png"
END_BRANCH = None
REMOVE = []
BEAK_SINGLE_LINE = False
OUT_LOG = HERE / "preview/oneline-trace.log"
PREVIEW = True
SHARP_TURN = 110        # a junction transition turning more than this (deg) becomes a crisp corner


# =================================================================== helpers
def unit(v):
    n = np.linalg.norm(v)
    return v / n if n > 1e-9 else v * 0


def arclen(p):
    return np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])


def resample(p, step):
    s = arclen(p)
    if s[-1] < 1e-9:
        return p[:1].copy()
    n = max(2, int(math.ceil(s[-1] / step)) + 1)
    t = np.linspace(0, s[-1], n)
    return np.stack([np.interp(t, s, p[:, 0]), np.interp(t, s, p[:, 1])], 1)


def cut_start(p, d):
    """drop the first d px of polyline p (keeps at least 2 pts)."""
    s = arclen(p)
    if d <= 0:
        return p
    if d >= s[-1] - 2:
        d = max(0, s[-1] - 2)
    i = np.searchsorted(s, d)
    if i >= len(p):
        return p[-2:]
    f = (d - s[i - 1]) / max(s[i] - s[i - 1], 1e-9)
    q = p[i - 1] + f * (p[i] - p[i - 1])
    return np.vstack([q, p[i:]])


def cut_end(p, d):
    return cut_start(p[::-1], d)[::-1]


def hermite(p0, t0, p1, t1, n=None, k=1.0):
    d = np.linalg.norm(p1 - p0)
    if n is None:
        n = max(3, int(d / 2))
    m0, m1 = unit(t0) * d * k, unit(t1) * d * k
    s = np.linspace(0, 1, n)[:, None]
    h00 = 2 * s**3 - 3 * s**2 + 1
    h10 = s**3 - 2 * s**2 + s
    h01 = -2 * s**3 + 3 * s**2
    h11 = s**3 - s**2
    return h00 * p0 + h10 * m0 + h01 * p1 + h11 * m1


def angle_deg(a, b):
    return math.degrees(math.acos(float(np.clip(np.dot(unit(a), unit(b)), -1, 1))))


# =================================================================== skeleton
def load_mask():
    im = np.asarray(Image.open(SRC).convert("L")).astype(float)
    return im > THRESH


def build_graph(mask):
    sk = skeletonize(mask)
    H, W = sk.shape
    K = np.ones((3, 3), int)
    nb = ndi.convolve(sk.astype(int), K, mode="constant") - 1
    nodepx = sk & (nb != 2)
    nlab, nn = ndi.label(nodepx, structure=np.ones((3, 3)))
    elab, ne = ndi.label(sk & ~nodepx, structure=np.ones((3, 3)))
    nodes = {}
    for i in range(1, nn + 1):
        ys, xs = np.nonzero(nlab == i)
        nodes[i] = np.array([xs.mean(), ys.mean()])
    edges = []
    for j in range(1, ne + 1):
        ys, xs = np.nonzero(elab == j)
        pix = set(zip(ys.tolist(), xs.tolist()))
        # which node clusters touch this component, and where
        touch = []
        for (y, x) in pix:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < H and 0 <= xx < W and nlab[yy, xx]:
                        touch.append((nlab[yy, xx], (y, x)))
        ends = {}
        for nid, px in touch:
            ends.setdefault(nid, set()).add(px)
        # endpoints of the component: pixels with <=1 neighbour inside
        def cnb(p):
            return [(p[0] + dy, p[1] + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                    if (dy or dx) and (p[0] + dy, p[1] + dx) in pix]
        tips = [p for p in pix if len(cnb(p)) <= 1]
        # geodesic path between the two component tips (BFS)
        if len(pix) == 1:
            order = list(pix)
        else:
            a = tips[0] if tips else next(iter(pix))
            prev = {a: None}
            q = [a]
            far = a
            while q:
                nq = []
                for p in q:
                    for r in cnb(p):
                        if r not in prev:
                            prev[r] = p
                            nq.append(r)
                            far = r
                q = nq
            b = tips[1] if len(tips) > 1 else far
            order = []
            p = b
            while p is not None:
                order.append(p)
                p = prev[p]
            order = order[::-1]
        pts = np.array([[x, y] for y, x in order], float)
        # attach to nodes at each end
        def nearest_node(px):
            best = None
            for nid, s in ends.items():
                dmin = min(abs(px[0] - a) + abs(px[1] - b) for a, b in s)
                if best is None or dmin < best[0]:
                    best = (dmin, nid)
            return best[1] if best else None
        u = nearest_node(order[0])
        v = nearest_node(order[-1])
        if u is None or v is None:
            continue
        if u == v and len(ends) == 1 and len(pts) < 3:
            continue
        pts = np.vstack([nodes[u], pts, nodes[v]])
        edges.append(dict(u=u, v=v, pts=pts))
    # direct node-node adjacencies cannot exist (adjacent node px share a label)
    return sk, nodes, edges


class Graph:
    def __init__(self, nodes, edges):
        self.nodes = dict(nodes)
        self.edges = {i: e for i, e in enumerate(edges)}
        self.tip = {}          # node -> hairpin dict
        self.kind = {}         # node -> 'X' crossing etc.
        self.members = {n: [n] for n in nodes}
        self.virtual = {}      # edge id -> connector spec
        self.junction = set()  # nodes that are junctions in the source drawing

    def inc(self, n):
        out = []
        for i, e in self.edges.items():
            if e["u"] == n:
                out.append((i, 0))
            if e["v"] == n:
                out.append((i, 1))
        return out

    def deg(self, n):
        return len(self.inc(n))

    def length(self, i):
        e = self.edges[i]
        return float(arclen(e["pts"])[-1]) if e["pts"] is not None else 0.0

    def half_pts(self, i, end):
        """polyline of edge i oriented away from its end `end` (0=u, 1=v)."""
        p = self.edges[i]["pts"]
        return p if end == 0 else p[::-1]

    def other(self, i, end):
        e = self.edges[i]
        return e["v"] if end == 0 else e["u"]

    def nearest(self, xy):
        xy = np.array(xy, float)
        return min(self.nodes, key=lambda n: np.linalg.norm(self.nodes[n] - xy))

    def out_dir(self, i, end, near=TRIM, far=TRIM + 16):
        p = self.half_pts(i, end)
        s = arclen(p)
        if s[-1] < far:
            near, far = s[-1] * 0.3, s[-1] * 0.8
        a = p[np.searchsorted(s, near).clip(0, len(p) - 1)]
        b = p[np.searchsorted(s, far).clip(0, len(p) - 1)]
        return unit(b - a)

    def drop_edge(self, i):
        del self.edges[i]

    def merge_deg2(self, n):
        """join the two edges at a plain degree-2 node."""
        inc = self.inc(n)
        if len(inc) != 2 or inc[0][0] == inc[1][0] or n in self.tip or n in self.kind:
            return False
        (i, ei), (j, ej) = inc
        a = self.half_pts(i, ei)[::-1]   # ends at n
        b = self.half_pts(j, ej)         # starts at n
        ua = self.other(i, ei)
        vb = self.other(j, ej)
        self.edges[i] = dict(u=ua, v=vb, pts=np.vstack([a, b[1:]]))
        del self.edges[j]
        del self.nodes[n]
        return True


# =================================================================== cleaning
def clean(G, mask, w, log):
    dt = ndi.distance_transform_edt(mask)
    # 1. tiny self loops
    for i in list(G.edges):
        e = G.edges[i]
        if e["u"] == e["v"] and G.length(i) < 20:
            log(f"  drop skeleton self-loop {G.length(i):.0f}px at {fmt(G.nodes[e['u']])}")
            G.drop_edge(i)
    changed = True
    while changed:
        changed = False
        for n in list(G.nodes):
            if n not in G.nodes:
                continue
            if G.deg(n) == 0:
                del G.nodes[n]
                changed = True
        for n in list(G.nodes):
            if n not in G.nodes or G.deg(n) != 1:
                continue
            (i, end), = G.inc(n)
            j = G.other(i, end)
            L = G.length(i)
            if L >= JUNK_SPUR or j == n:
                continue
            if G.deg(j) == 3:
                G.tip[j] = dict(tip=G.nodes[n].copy(), spur=G.half_pts(i, 1 - end).copy(), why="acute tip (skeleton stub)")
                log(f"  {L:.0f}px stub at {fmt(G.nodes[n])}: acute V tip -> hairpin at {fmt(G.nodes[j])}")
            else:
                log(f"  drop {L:.0f}px skeleton junk at {fmt(G.nodes[n])}")
            G.drop_edge(i)
            del G.nodes[n]
            changed = True
    # 2. spurs at acute V's (two arms leave together, away from the spur) are hairpin tips
    for n in sorted(G.nodes, key=lambda n: tuple(G.nodes[n])):
        if n not in G.nodes or G.deg(n) != 1:
            continue
        (i, end), = G.inc(n)
        j = G.other(i, end)
        L = G.length(i)
        if L > HAIRPIN_SPUR_MAX or G.deg(j) != 3 or j in G.tip:
            continue
        spur_dir = G.out_dir(i, 1 - end, near=0, far=min(L, 15))
        arms = [(a, b) for a, b in G.inc(j) if a != i]
        angs = [angle_deg(G.out_dir(a, b, near=5, far=25), spur_dir) for a, b in arms]
        ok = all(a >= HAIRPIN_V_ANGLE for a in angs)
        log(f"  spur {L:.0f}px {fmt(G.nodes[j])}->{fmt(G.nodes[n])}: arm angles to spur "
            f"{angs[0]:.0f},{angs[1]:.0f} deg -> {'HAIRPIN tip (not an end)' if ok else 'real free end'}")
        if ok:
            G.tip[j] = dict(tip=G.nodes[n].copy(), spur=G.half_pts(i, 1 - end).copy(), why="acute V hairpin")
            G.drop_edge(i)
            del G.nodes[n]
    # 3. merge X crossings (pairs of 3-way nodes joined by a short edge)
    cands = sorted([(G.length(i), i) for i, e in G.edges.items()
                    if e["u"] != e["v"] and G.length(i) < CROSS_MERGE
                    and G.deg(e["u"]) == 3 and G.deg(e["v"]) == 3])
    used = set()
    for L, i in cands:
        e = G.edges[i]
        u, v = e["u"], e["v"]
        if u in used or v in used or u in G.tip or v in G.tip:
            continue
        # branch directions measured from the merged centre must form two straight pairs
        c = (G.nodes[u] + G.nodes[v]) / 2
        branches = []
        for n in (u, v):
            for a, b in G.inc(n):
                if a == i:
                    continue
                p = G.half_pts(a, b)
                s = arclen(p)
                q = p[np.searchsorted(s, TRIM + 10).clip(0, len(p) - 1)]
                branches.append(unit(q - c))
        best = min(pairings(list(range(4))), key=lambda P: sum(180 - angle_deg(branches[x], branches[y]) for x, y in P))
        dev = [180 - angle_deg(branches[x], branches[y]) for x, y in best]
        if max(dev) > 45:
            log(f"  {L:.0f}px link {fmt(G.nodes[u])}-{fmt(G.nodes[v])} not a clean X (deviation {dev})")
            continue
        used |= {u, v}
        # keep the edge geometry attached to the original nodes; relabel v -> u
        for a, b in G.inc(v):
            if a == i:
                continue
            if G.edges[a]["u"] == v:
                G.edges[a]["u"] = u
            if G.edges[a]["v"] == v:
                G.edges[a]["v"] = u
        G.drop_edge(i)
        G.members[u] = [u, v]
        G.kind[u] = "X"
        G.nodes[u] = c
        del G.nodes[v]
        log(f"  X crossing at {fmt(c)} (skeleton split it into two 3-way nodes {L:.0f}px apart); "
            f"straight-through deviation {dev[0]:.0f},{dev[1]:.0f} deg")
    # 4. collapse plain degree-2 nodes
    for n in list(G.nodes):
        if n in G.nodes and G.deg(n) == 2:
            G.merge_deg2(n)
    return dt


def pairings(items):
    if not items:
        yield []
        return
    a = items[0]
    for k in range(1, len(items)):
        rest = items[1:k] + items[k + 1:]
        for P in pairings(rest):
            yield [(a, items[k])] + P


def fmt(p):
    return f"({p[0]:.0f},{p[1]:.0f})"


# =================================================================== edits
def apply_edits(G, log):
    edits = []
    for k, (jxy, txy) in enumerate(HAIRPIN_BRIDGES, 1):
        j, t = G.nearest(jxy), G.nearest(txy)
        assert G.deg(t) == 1, f"bridge tip {txy} is not a free end"
        (i, end), = G.inc(t)
        assert G.other(i, end) == j, f"bridge {jxy}->{txy}: no direct edge"
        G.tip[j] = dict(tip=G.nodes[t].copy(), spur=G.half_pts(i, 1 - end).copy(), why="edit", edit=k)
        edits.append(dict(n=k, kind="hairpin", at=G.nodes[t].copy(), junction=G.nodes[j].copy(),
                          spur_len=G.length(i)))
        log(f"  edit {k}: free end {fmt(G.nodes[t])} + T {fmt(G.nodes[j])} -> hairpin "
            f"(stub {G.length(i):.0f}px, pen goes out and back)")
        G.drop_edge(i)
        del G.nodes[t]
    nid = max(G.edges) + 1
    for k, c in enumerate(CONNECTORS, len(HAIRPIN_BRIDGES) + 1):
        a, b = G.nearest(c["a"]), G.nearest(c["b"])

        def branch(n, xy):
            xy = np.array(xy, float)
            return min(G.inc(n), key=lambda h: np.min(np.linalg.norm(G.edges[h[0]]["pts"] - xy, axis=1)))
        spec = dict(a_branch=branch(a, c["a_from"]), b_branch=branch(b, c["b_into"]), label=c["label"])
        G.edges[nid] = dict(u=a, v=b, pts=None)
        G.virtual[nid] = spec
        edits.append(dict(n=k, kind="connector", a=G.nodes[a].copy(), b=G.nodes[b].copy(), label=c["label"]))
        log(f"  edit {k}: connector {fmt(G.nodes[a])} -> {fmt(G.nodes[b])} ({c['label']})")
        nid += 1
    return edits


def remove_segments(G, log):
    """drop whole source segments (variant B).  Returns their polylines."""
    removed = []
    if BEAK_SINGLE_LINE:
        # the beak tip stops being a hairpin: restore its stub as a real edge
        j = next(n for n, hp in G.tip.items() if hp["why"] != "edit" and arclen(hp["spur"])[-1] > 40)
        hp = G.tip.pop(j)
        t = max(G.nodes) + 1
        G.nodes[t] = hp["tip"].copy()
        G.edges[max(G.edges) + 1] = dict(u=j, v=t, pts=hp["spur"].copy())
    for xy in REMOVE:
        xy = np.array(xy, float)
        i = min((i for i in G.edges if G.edges[i]["pts"] is not None),
                key=lambda i: np.min(np.linalg.norm(G.edges[i]["pts"] - xy, axis=1)))
        e = G.edges[i]
        removed.append(e["pts"].copy())
        log(f"  remove segment {fmt(G.nodes[e['u']])} -> {fmt(G.nodes[e['v']])} ({G.length(i):.0f}px, picked by {fmt(xy)})")
        G.drop_edge(i)
    if BEAK_SINGLE_LINE:
        # upper beak + stub become one straight line out to the tip
        tipn = max(G.nodes)
        jn = G.other(*G.inc(tipn)[0])
        G.junction.discard(jn)
        G.merge_deg2(jn)
        (i, end), = G.inc(tipn)
        p = G.half_pts(i, 1 - end)                      # ends at the tip
        tip = p[-1]
        body = cut_end(p, 95)                            # stub (71px) + merge zone
        line = np.linspace(body[-1], tip, 30)[1:]
        q = np.vstack([body, line])
        G.edges[i]["pts"] = q if end == 1 else q[::-1]
        log(f"  beak drawn as a single line, straight out to the tip {fmt(tip)}")
    return removed


# =================================================================== trail
def node_options(G, n, start, end):
    """list of (cost, pairing) at node n; pairing = list of (halfA, halfB); unpaired allowed at ends."""
    inc = G.inc(n)
    forced = []
    rest = list(inc)
    for vid, spec in G.virtual.items():
        for h_v, br in (((vid, 0), spec["a_branch"]), ((vid, 1), spec["b_branch"])):
            if h_v in rest and br in rest:
                forced.append((h_v, br))
                rest.remove(h_v)
                rest.remove(br)
    dirs = {h: G.out_dir(*h) for h in rest}
    opts = []
    nfree = 1 if n in (start, end) else 0
    if start == end == n:
        nfree = 2
    for free in itertools.combinations(rest, nfree):
        if n == end and END_BRANCH is not None and n != start:
            want = min(rest, key=lambda h: np.min(np.linalg.norm(G.edges[h[0]]["pts"] - np.array(END_BRANCH, float), axis=1)))
            if want not in free:
                continue
        r = [h for h in rest if h not in free]
        if len(r) % 2:
            continue
        for P in pairings(r):
            cost = sum(180 - angle_deg(dirs[a], dirs[b]) for a, b in P)
            opts.append((cost, forced + P, list(free)))
    if not opts:
        opts = [(0, forced, [])]
    return sorted(opts, key=lambda o: o[0])


def find_trail(G, start, end, log):
    nodes = sorted(G.nodes)
    options = {n: node_options(G, n, start, end) for n in nodes}
    combos = sorted(itertools.product(*[range(len(options[n])) for n in nodes]),
                    key=lambda c: sum(options[n][k][0] for n, k in zip(nodes, c)))
    total = len(G.edges)
    for c in combos:
        mate = {}
        for n, k in zip(nodes, c):
            for a, b in options[n][k][1]:
                mate[(n, a)] = b
                mate[(n, b)] = a
        free = options[start][c[nodes.index(start)]][2]
        if not free:
            continue
        h = free[0]
        n = start
        trail = []
        seen = set()
        while True:
            i, end_ = h
            if i in seen:
                break
            seen.add(i)
            trail.append((i, end_))
            m = G.other(i, end_)
            arr = (i, 1 - end_)
            if (m, arr) not in mate:
                n = m
                break
            h = mate[(m, arr)]
        if len(trail) == total and n == end:
            log(f"  single trail found, total turning cost {sum(options[n][k][0] for n, k in zip(nodes, c)):.0f} deg")
            return trail
    raise RuntimeError("no single trail with these edits")


# =================================================================== geometry
def assemble(G, trail, dt, w, start, end, log):
    """returns polyline (N,2) and set of corner indices."""
    def trim_at(n, final=False):
        if G.deg(n) == 1:
            return 0.0
        if n == start:
            return 0.0
        if n == end:
            return 0.0 if (final and not END_OVERRUN) else TRIM
        if n in G.tip:
            return None    # decided by width
        if n in G.kind and G.deg(n) == 2:
            return TRIM * 1.7      # former crossing, now a pass-through: bridge the whole blob
        if G.deg(n) >= 3 or n in G.kind or n in G.junction:
            return TRIM
        return 0.0

    def width_trim(pts):
        """distance from a hairpin junction until the arm is back to plain width."""
        s = arclen(pts)
        for k in range(len(pts)):
            x, y = pts[k]
            if 2 * dt[int(round(y)), int(round(x))] < 1.2 * w and s[k] > 6:
                return float(min(max(s[k], 8), 45))
        return 20.0

    # oriented, trimmed pieces
    pieces = []
    for (i, e0) in trail:
        a, b = G.edges[i]["u"], G.edges[i]["v"]
        if e0 == 1:
            a, b = b, a
        if i in G.virtual:
            pieces.append(dict(i=i, a=a, b=b, pts=None))
            continue
        p = G.half_pts(i, e0).copy()
        ta, tb = trim_at(a), trim_at(b, final=(i == trail[-1][0]))
        if a == end and a != start and not END_OVERRUN:
            # the through-line leaving the end junction starts exactly at the node, where
            # the final edge will stop: the line stays straight, the end cap hides inside
            ta = 0.0
        if ta is None:
            ta = width_trim(p)
            if arclen(G.tip[a]["spur"])[-1] >= 25:   # long merged stub: arm skeleton bends in near it
                ta = max(ta, 1.3 * w)
        if tb is None:
            tb = width_trim(p[::-1])
            if arclen(G.tip[b]["spur"])[-1] >= 25:
                tb = max(tb, 1.3 * w)
        L = arclen(p)[-1]
        if ta + tb > L - 4:
            f = (L - 4) / (ta + tb)
            ta, tb = ta * f, tb * f
        p = cut_end(cut_start(p, ta), tb)
        pieces.append(dict(i=i, a=a, b=b, pts=p))

    def tan_start(p, d=10):
        s = arclen(p)
        return unit(p[min(np.searchsorted(s, d), len(p) - 1)] - p[0])

    def tan_end(p, d=10):
        return -tan_start(p[::-1], d)

    out = [pieces[0]["pts"]]
    corners = []
    count = lambda: sum(len(q) for q in out)
    for k in range(1, len(pieces)):
        prv, cur = pieces[k - 1], pieces[k]
        n = prv["b"]
        if cur["pts"] is None:     # virtual connector: bridge prv end -> next piece start
            nxt = pieces[k + 1]
            p0, t0 = prv["pts"][-1], tan_end(prv["pts"])
            p1, t1 = nxt["pts"][0], tan_start(nxt["pts"])
            out.append(hermite(p0, t0, p1, t1)[1:-1])
            cur["geom"] = out[-1]
            continue
        if prv["pts"] is None:
            out.append(cur["pts"])
            continue
        p0, t0 = prv["pts"][-1], tan_end(prv["pts"])
        p1, t1 = cur["pts"][0], tan_start(cur["pts"])
        if n in G.tip:
            hp = G.tip[n]
            spur, tip = hp["spur"], hp["tip"]
            Ls = arclen(spur)[-1]
            if Ls < 25:
                # short stub at an acute tip: straight in, sharp turn, straight out
                corners.append(count())
                out.append(tip[None, :])
            else:
                # long merged stub (a wedge where two lines converge): each pass runs
                # along its own side, offset from the centreline by half the extra
                # width; the extra width is modelled as a straight taper to 0 at the tip
                sp = resample(spur, 2.0)
                ss = arclen(sp)
                tang = np.gradient(sp, axis=0)
                nrm = np.stack([-tang[:, 1], tang[:, 0]], 1)
                nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
                raw = np.array([2 * dt[int(round(y)), int(round(x))] - w for x, y in sp])
                sel = (ss > w) & (ss < Ls - w)
                x_ = Ls - ss[sel]
                slope = float(np.sum(x_ * raw[sel]) / max(np.sum(x_ * x_), 1e-9)) if sel.any() else 0.0
                if LONG_HAIRPIN == "measured":
                    r2 = np.where(ss < w * 0.6, w, raw)   # junction pixels are not the wedge
                    sep = np.minimum.accumulate(np.clip(r2, 0, w))
                    sep = ndi.gaussian_filter1d(sep, 3, mode="nearest")
                else:
                    sep = np.clip(slope * (Ls - ss), 0, w)
                side = np.sign(np.dot(p0 - sp[0], nrm[0])) or 1.0
                outp = sp + nrm * (side * sep / 2)[:, None]
                retp = (sp - nrm * (side * sep / 2)[:, None])[::-1]
                if LONG_HAIRPIN != "measured":
                    outp[-1] = retp[0] = tip
                k0 = int(np.searchsorted(ss, w * 0.8))
                t0, t1 = tan_end(prv["pts"], 20), tan_start(cur["pts"], 20)
                outp, retp = outp[k0:], retp[:len(retp) - k0]
                if LONG_HAIRPIN == "chord":
                    # each pass heads (almost) straight from its arm to the tip
                    c_out = unit(tip - p0)
                    c_ret = unit(p1 - tip)
                    outp = hermite(p0, t0, tip, c_out, k=0.45)
                    retp = hermite(tip, c_ret, p1, t1, k=0.45)
                    out.append(outp[1:])
                    corners.append(count() - 1)
                    out.append(retp[1:-1])
                else:
                    out.append(hermite(p0, t0, outp[0], tan_start(outp))[1:-1])
                    out.append(outp)
                    corners.append(count() - 1)
                    if np.linalg.norm(retp[0] - outp[-1]) > 1:
                        corners.append(count())
                        out.append(retp[:1])
                    out.append(retp[1:])
                    out.append(hermite(retp[-1], tan_end(retp), p1, t1)[1:-1])
                log(f"  hairpin over {Ls:.0f}px stub at {fmt(tip)}: taper {slope:.3f} px/px")
            out.append(cur["pts"])
            continue
        # ordinary junction / crossing: smooth Hermite bridge (crisp corner if it doubles back)
        if angle_deg(t0, t1) > SHARP_TURN:
            corners.append(count())
            out.append(G.nodes[n][None, :])
        else:
            out.append(hermite(p0, t0, p1, t1)[1:-1])
        out.append(cur["pts"])
    # hidden end: run the last edge on under the stroke already drawn through END
    last = pieces[-1]
    tail_ext = None
    for kk, pc in enumerate(pieces[:-1]):
        if pc["pts"] is not None and pc["a"] == end and kk > 0:
            tail_ext = pc["pts"][0]
    if tail_ext is not None and END_OVERRUN:
        nxt_dir = None
        for pc in pieces[:-1]:
            if pc["pts"] is not None and pc["a"] == end:
                nxt_dir = tan_start(pc["pts"], 20)
        out.append(hermite(last["pts"][-1], tan_end(last["pts"], 20), tail_ext, nxt_dir)[1:])
    poly = np.vstack([q for q in out if len(q)])
    return poly, corners


def find_corners(poly, explicit):
    s = arclen(poly)
    flags = []
    ang = np.zeros(len(poly))
    for k in range(len(poly)):
        a = np.searchsorted(s, s[k] - CORNER_WIN)
        b = np.searchsorted(s, s[k] + CORNER_WIN).clip(0, len(poly) - 1)
        if a >= k or b <= k:
            continue
        ang[k] = angle_deg(poly[k] - poly[a], poly[b] - poly[k])
    for k in range(1, len(poly) - 1):
        if ang[k] >= CORNER_ANGLE:
            a = np.searchsorted(s, s[k] - CORNER_WIN)
            b = np.searchsorted(s, s[k] + CORNER_WIN)
            if ang[k] == ang[a:b + 1].max():
                if all(abs(s[k] - s[e]) > 2 * CORNER_WIN for e in explicit):
                    flags.append(k)
    return sorted(set(explicit) | set(flags))


def sharpen_corners(poly, corners, explicit, log):
    """The skeleton rounds off the inside of a sharp turn; rebuild each detected
    corner as the intersection of the incoming and outgoing tangent lines."""
    s = arclen(poly)
    out, newc, last = [], [], 0
    W = CORNER_WIN * 1.5
    for c in corners:
        if c in explicit:
            out.append(poly[last:c])
            newc.append(sum(len(q) for q in out))
            out.append(poly[c:c + 1])
            last = c + 1
            continue
        a = int(np.searchsorted(s, s[c] - W))
        b = int(np.searchsorted(s, s[c] + W))
        a2 = int(np.searchsorted(s, s[c] - 3 * W))
        b2 = min(int(np.searchsorted(s, s[c] + 3 * W)), len(poly) - 1)
        p, r = poly[a], unit(poly[a] - poly[a2])
        q, t = poly[b], unit(poly[b2] - poly[b])
        den = r[0] * t[1] - r[1] * t[0]
        apex = poly[c]
        if abs(den) > 1e-6:
            lam = ((q - p)[0] * t[1] - (q - p)[1] * t[0]) / den
            cand = p + lam * r
            if 0 < lam < 4 * W and np.linalg.norm(cand - poly[c]) < SHARPEN_MAX:
                apex = cand
        log(f"  sharpen corner {fmt(poly[c])} -> apex {fmt(apex)}")
        out.append(poly[last:a + 1])
        newc.append(sum(len(q_) for q_ in out))
        out.append(apex[None, :])
        last = b
    out.append(poly[last:])
    return np.vstack([q for q in out if len(q)]), newc


# =================================================================== bezier fit (Schneider)
def bez(ctrl, t):
    t = np.asarray(t)[:, None]
    p0, p1, p2, p3 = ctrl
    return (1 - t)**3 * p0 + 3 * (1 - t)**2 * t * p1 + 3 * (1 - t) * t**2 * p2 + t**3 * p3


def bez_d1(ctrl, t):
    t = np.asarray(t)[:, None]
    p0, p1, p2, p3 = ctrl
    return 3 * (1 - t)**2 * (p1 - p0) + 6 * (1 - t) * t * (p2 - p1) + 3 * t**2 * (p3 - p2)


def bez_d2(ctrl, t):
    t = np.asarray(t)[:, None]
    p0, p1, p2, p3 = ctrl
    return 6 * (1 - t) * (p2 - 2 * p1 + p0) + 6 * t * (p3 - 2 * p2 + p1)


def gen_bezier(pts, u, t1, t2):
    p0, p3 = pts[0], pts[-1]
    A1 = (3 * (1 - u)**2 * u)[:, None] * t1
    A2 = (3 * (1 - u) * u**2)[:, None] * t2
    C = np.array([[np.sum(A1 * A1), np.sum(A1 * A2)], [np.sum(A1 * A2), np.sum(A2 * A2)]])
    tmp = pts - bez([p0, p0, p3, p3], u)
    X = np.array([np.sum(A1 * tmp), np.sum(A2 * tmp)])
    det = C[0, 0] * C[1, 1] - C[0, 1] * C[1, 0]
    seg = np.linalg.norm(p3 - p0)
    if abs(det) > 1e-12:
        a1 = (X[0] * C[1, 1] - X[1] * C[0, 1]) / det
        a2 = (C[0, 0] * X[1] - C[1, 0] * X[0]) / det
    else:
        a1 = a2 = seg / 3
    if a1 < seg * 1e-3 or a2 < seg * 1e-3 or a1 > seg * 2 or a2 > seg * 2:
        a1 = a2 = seg / 3
    return [p0, p0 + t1 * a1, p3 + t2 * a2, p3]


def reparam(ctrl, pts, u):
    d = bez(ctrl, u) - pts
    d1, d2 = bez_d1(ctrl, u), bez_d2(ctrl, u)
    num = np.sum(d * d1, 1)
    den = np.sum(d1 * d1, 1) + np.sum(d * d2, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        nu = np.where(np.abs(den) > 1e-12, u - num / den, u)
    return np.clip(nu, 0, 1)


def fit_cubic(pts, t1, t2, err, depth=0):
    if len(pts) == 2:
        d = np.linalg.norm(pts[1] - pts[0]) / 3
        return [[pts[0], pts[0] + t1 * d, pts[1] + t2 * d, pts[1]]]
    u = arclen(pts)
    u = u / u[-1]
    ctrl = gen_bezier(pts, u, t1, t2)
    for _ in range(6):
        dist = np.linalg.norm(bez(ctrl, u) - pts, axis=1)
        if dist.max() < err:
            return [ctrl]
        u = reparam(ctrl, pts, u)
        ctrl = gen_bezier(pts, u, t1, t2)
    dist = np.linalg.norm(bez(ctrl, u) - pts, axis=1)
    if dist.max() < err or depth > 12:
        return [ctrl]
    k = int(np.argmax(dist[1:-1])) + 1
    k = min(max(k, 2), len(pts) - 3) if len(pts) > 5 else max(1, min(k, len(pts) - 2))
    tc = unit(pts[k - 1] - pts[k + 1])
    return fit_cubic(pts[:k + 1], t1, tc, err, depth + 1) + fit_cubic(pts[k:], -tc, t2, err, depth + 1)


def fit_path(poly, corners, err):
    idx = [0] + [c for c in corners if 0 < c < len(poly) - 1] + [len(poly) - 1]
    segs = []
    for a, b in zip(idx[:-1], idx[1:]):
        span = poly[a:b + 1]
        sp = resample(span, 2.0)
        if len(sp) > 8:
            sm = sp.copy()
            sm[:, 0] = ndi.gaussian_filter1d(sp[:, 0], 1.6, mode="nearest")
            sm[:, 1] = ndi.gaussian_filter1d(sp[:, 1], 1.6, mode="nearest")
            # pin span ends (corners stay exactly where they are)
            r = np.minimum(np.arange(len(sp)), np.arange(len(sp))[::-1])
            wgt = np.clip(r / 4.0, 0, 1)[:, None]
            sp = sp * (1 - wgt) + sm * wgt
        t1 = unit(sp[min(3, len(sp) - 1)] - sp[0])
        t2 = unit(sp[max(-4, -len(sp))] - sp[-1])
        segs += fit_cubic(sp, t1, t2, err)
    return segs


# =================================================================== svg / render
def svg_path_d(segs, k):
    f = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
    s = segs[0][0] * k
    d = [f"M{f(s[0])} {f(s[1])}"]
    for c in segs:
        p1, p2, p3 = c[1] * k, c[2] * k, c[3] * k
        d.append(f"C{f(p1[0])} {f(p1[1])} {f(p2[0])} {f(p2[1])} {f(p3[0])} {f(p3[1])}")
    return "".join(d)


def svg_doc(d, sw, color="#FFFFFF", extra="", bg=None):
    bgr = f'<rect width="{VIEW}" height="{VIEW}" fill="{bg}"/>' if bg else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEW} {VIEW}">{bgr}'
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{sw:g}" '
            f'stroke-linecap="round" stroke-linejoin="round"{extra}/></svg>')


def render(svg, size):
    return Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg, width=size, height=size)))).convert("RGBA")


def sample_segs(segs, per=24):
    return np.vstack([bez(c, np.linspace(0, 1, per, endpoint=(i == len(segs) - 1))) for i, c in enumerate(segs)])


def self_intersections(poly, skip):
    """crossings between non-neighbouring parts of a polyline (skip = arclength window)."""
    s = arclen(poly)
    P, Q = poly[:-1], poly[1:]
    hits = []
    lo = np.minimum(P, Q)
    hi = np.maximum(P, Q)
    for i in range(len(P)):
        j = np.arange(i + 2, len(P))
        j = j[(s[j] - s[i + 1]) > skip]
        if not len(j):
            continue
        m = (lo[j, 0] <= hi[i, 0]) & (hi[j, 0] >= lo[i, 0]) & (lo[j, 1] <= hi[i, 1]) & (hi[j, 1] >= lo[i, 1])
        for jj in j[m]:
            a, b, c, d = P[i], Q[i], P[jj], Q[jj]
            r, q = b - a, d - c
            den = r[0] * q[1] - r[1] * q[0]
            if abs(den) < 1e-12:
                continue
            t = ((c - a)[0] * q[1] - (c - a)[1] * q[0]) / den
            u = ((c - a)[0] * r[1] - (c - a)[1] * r[0]) / den
            if 0 <= t <= 1 and 0 <= u <= 1:
                hits.append((a + t * r, s[i] + t * np.linalg.norm(r), s[jj] + u * np.linalg.norm(q)))
    # merge duplicates
    out = []
    for h in hits:
        if all(np.linalg.norm(h[0] - o[0]) > 6 for o in out):
            out.append(h)
    return out


# =================================================================== main
def main(write=True):
    logs = []

    def log(m=""):
        print(m)
        logs.append(m)

    mask = load_mask()
    H = mask.shape[0]
    sk, nodes, edges = build_graph(mask)
    dt0 = ndi.distance_transform_edt(mask)
    w = 2 * float(np.median(dt0[sk]))
    log(f"source {mask.shape[1]}x{H}, skeleton {int(sk.sum())} px, measured line width ~{w:.1f} px "
        f"(2*median EDT on skeleton; area/skeleton = {mask.sum() / sk.sum():.1f})")
    G = Graph(nodes, edges)
    raw_ends = [n for n in G.nodes if G.deg(n) == 1]
    raw_j = [n for n in G.nodes if G.deg(n) >= 3]
    log(f"raw skeleton graph: {len(G.nodes)} nodes, {len(G.edges)} edges; "
        f"{len(raw_ends)} end pixels {', '.join(fmt(G.nodes[n]) for n in sorted(raw_ends, key=lambda n: G.nodes[n][0]))}")
    log("cleaning:")
    dt = clean(G, mask, w, log)
    odd = sorted([n for n in G.nodes if G.deg(n) % 2], key=lambda n: G.nodes[n][0])
    log("after cleaning, odd nodes (free ends and T-junctions):")
    for n in odd:
        log(f"  {'free end' if G.deg(n) == 1 else 'T-junction'} at {fmt(G.nodes[n])} (degree {G.deg(n)})")
    G.junction = {n for n in G.nodes if G.deg(n) >= 3}
    log("edits:")
    edits = apply_edits(G, log)
    removed = remove_segments(G, log)
    start, end = G.nearest(START_NODE), G.nearest(END_NODE)
    odd2 = sorted([n for n in G.nodes if G.deg(n) % 2], key=lambda n: G.nodes[n][0])
    log(f"odd nodes after edits: {', '.join(fmt(G.nodes[n]) for n in odd2)} ; start {fmt(G.nodes[start])} end {fmt(G.nodes[end])}")
    assert set(odd2) == {start, end}, "edits do not leave exactly the chosen endpoints odd"
    trail = find_trail(G, start, end, log)
    poly, corners = assemble(G, trail, dt, w, start, end, log)
    explicit = list(corners)
    corners = find_corners(poly, corners)
    poly, corners = sharpen_corners(poly, corners, explicit, log)
    log("  corners: " + ", ".join(fmt(poly[c]) for c in corners))
    segs = fit_path(poly, corners, FIT_ERROR)
    k = VIEW / H

    # stroke width: best IoU against the source
    d = svg_path_d(segs, k)
    tgt = mask
    def iou_at(sw):
        im = np.asarray(render(svg_doc(d, sw), H))[:, :, 3] > 127
        return (im & tgt).sum() / (im | tgt).sum(), im
    if STROKE_WIDTH is None:
        cands = np.round(np.arange(w * k - 2.0, w * k + 2.01, 0.1), 1)
        scores = [(iou_at(c)[0], c) for c in cands]
        sw = max(scores)[1]
    else:
        sw = STROKE_WIDTH
    iou, rend = iou_at(sw)
    svg = svg_doc(d, sw)
    if write:
        OUT_SVG.write_text(svg + "\n")
    log(f"{'wrote' if write else 'computed'} {OUT_SVG.relative_to(HERE)}: {len(segs)} cubic segments, stroke-width {sw:g} "
        f"(= {sw / k:.1f} source px)")

    # ------------------------------------------------ checks
    import re
    txt = svg
    npath = len(re.findall(r"<path\b", txt))
    nel = len(re.findall(r"<(?!svg|/svg)[a-zA-Z]", txt))
    dd = re.search(r' d="([^"]+)"', txt).group(1)
    log("checks:")
    log(f"  elements: {nel} (paths: {npath}); M count {dd.count('M')}; Z count {dd.upper().count('Z')}; "
        f"C count {dd.count('C')}")
    dense = sample_segs(segs, 40)
    L = arclen(dense)[-1]
    log(f"  endpoints (svg units): start {fmt(dense[0] * k)} end {fmt(dense[-1] * k)}; "
        f"source px: start {fmt(dense[0])} end {fmt(dense[-1])}")
    log(f"  total length {L * k:.0f} svg units ({L:.0f} source px)")
    log(f"  IoU vs thresholded source at 1254 px: {iou:.4f}")
    xor = rend ^ tgt
    xdt = ndi.distance_transform_edt(xor)
    lab, nl = ndi.label(xor, structure=np.ones((3, 3)))
    regions = []
    thick = ndi.maximum(xdt, lab, range(1, nl + 1)) if nl else []
    for r in range(1, nl + 1):
        if thick[r - 1] * 2 >= w * 0.6:
            ys, xs = np.nonzero(lab == r)
            extra = (rend & (lab == r)).sum()
            miss = (tgt & (lab == r)).sum()
            regions.append(dict(c=(xs.mean(), ys.mean()), bbox=tuple(int(v) for v in (xs.min(), ys.min(), xs.max(), ys.max())),
                                area=len(xs), thick=thick[r - 1] * 2, extra=extra, miss=miss))
    log(f"  difference blobs thicker than 0.6x stroke width ({len(regions)}):")
    for g in regions:
        log(f"    at {fmt(g['c'])} bbox {g['bbox']} area {g['area']} px, max thickness {g['thick']:.0f} px "
            f"({'added ink' if g['extra'] > g['miss'] else 'missing ink'})")
    big = [g for g in regions if g["thick"] > w]
    log(f"  ...of which thicker than the stroke width ({w:.0f} px): {len(big)}")
    allhits = self_intersections(dense, skip=2.5 * w)
    contacts = [h for h in allhits if h[2] > L - 3 or h[1] < 3]
    hits = [h for h in allhits if not (h[2] > L - 3 or h[1] < 3)]
    log(f"  self-intersections (true crossings): {len(hits)}")
    for p, s1, s2 in hits:
        log(f"    at {fmt(p)} source px (arc {s1:.0f} / {s2:.0f} of {L:.0f})")
    for p, s1, s2 in contacts:
        log(f"  path end touches the stroke at {fmt(p)} (arc {s1:.0f}; the hidden end, not a crossing)")

    # ------------------------------------------------ previews
    if PREVIEW:
        make_preview(svg, d, sw, segs, k, mask, edits, corners, poly, dense, hits, regions)
    if write:
        make_video(d, sw, L * k)
        OUT_LOG.write_text("\n".join(logs) + "\n")
    return dict(d=d, sw=sw, segs=segs, dense=dense, k=k, removed=removed, edits=edits, iou=iou,
                hits=hits, L=L, svg=svg)


NAVY = (16, 29, 43)


def font(sz):
    try:
        f = ImageFont.truetype(str(FONT), sz)
        try:
            f.set_variation_by_axes([500])
        except Exception:
            pass
        return f
    except Exception:
        return ImageFont.load_default()


def dash_svg(d, sw, L, frac, bg=None, color="#FFFFFF"):
    if frac <= 0:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEW} {VIEW}">'
                + (f'<rect width="{VIEW}" height="{VIEW}" fill="{bg}"/>' if bg else "") + "</svg>")
    if frac >= 1:
        return svg_doc(d, sw, color, bg=bg)
    Lm = L * 1.02 + 10
    return svg_doc(d, sw, color, bg=bg, extra=f' stroke-dasharray="{L * frac:.2f} {Lm:.2f}"')


def make_preview(svg, d, sw, segs, k, mask, edits, corners, poly, dense, hits, regions):
    P = 560
    pad = 28
    head = 40
    navy_hex = "#%02x%02x%02x" % NAVY
    src = Image.open(SRC).convert("RGB").resize((P, P), Image.LANCZOS)
    tr = Image.new("RGB", (P, P), NAVY)
    tr.paste(render(svg_doc(d, sw), P), (0, 0), render(svg_doc(d, sw), P))
    # overlay at 2x then downsample
    S = 1254
    ov = Image.new("RGB", (S, S), NAVY)
    grey = Image.new("RGB", (S, S), (95, 105, 118))
    ov.paste(grey, (0, 0), Image.fromarray((mask * 255).astype(np.uint8)))
    dr = ImageDraw.Draw(ov)
    dr.line([tuple(p) for p in dense], fill=(255, 255, 255), width=3)
    for c in corners:
        x, y = poly[c]
        dr.ellipse([x - 12, y - 12, x + 12, y + 12], outline=(90, 160, 255), width=4)
    for p, _, _ in hits:
        dr.rectangle([p[0] - 16, p[1] - 16, p[0] + 16, p[1] + 16], outline=(0, 230, 255), width=4)
    f = font(44)
    edit_col = (255, 64, 160)
    for e in edits:
        c = e["at"] if e["kind"] == "hairpin" else (e["a"] + e["b"]) / 2
        if e["kind"] == "hairpin":
            c = (e["at"] + e["junction"]) / 2
        r = 60
        dr.ellipse([c[0] - r, c[1] - r, c[0] + r, c[1] + r], outline=edit_col, width=6)
        dr.text((c[0] + r * 0.75, c[1] - r * 1.45), str(e["n"]), fill=edit_col, font=f)
    s0, s1 = dense[0], dense[-1]
    dr.ellipse([s0[0] - 16, s0[1] - 16, s0[0] + 16, s0[1] + 16], fill=(60, 230, 90))
    dr.text((s0[0] - 80, s0[1] - 70), "start", fill=(60, 230, 90), font=f)
    dr.ellipse([s1[0] - 16, s1[1] - 16, s1[0] + 16, s1[1] + 16], fill=(255, 170, 30))
    dr.text((s1[0] - 30, s1[1] + 22), "end", fill=(255, 170, 30), font=f)
    ov = ov.resize((P, P), Image.LANCZOS)

    # progressive strip
    L = arclen(dense)[-1] * k
    nfr = 8
    fw = 260
    strip = Image.new("RGB", (nfr * (fw + 10) - 10, fw), NAVY)
    for i in range(nfr):
        frac = (i + 1) / nfr
        im = render(dash_svg(d, sw, L, frac, bg=navy_hex), fw).convert("RGB")
        # mark pen head
        sd = arclen(dense)
        idx = min(int(np.searchsorted(sd, frac * sd[-1])), len(dense) - 1)
        x, y = dense[idx] * fw / 1254
        ImageDraw.Draw(im).ellipse([x - 5, y - 5, x + 5, y + 5], fill=(255, 170, 30))
        ImageDraw.Draw(im).text((8, 6), f"{int(frac * 100)}%", fill=(180, 190, 200), font=font(18))
        strip.paste(im, (i * (fw + 10), 0))

    # small sizes: actual pixels, plus nearest-neighbour blow-ups of 32 and 64
    sizes = [32, 64, 128]
    mults = [1.0, 1.5, 2.0]
    gap = 18
    rowh = 128 + 34
    small = Image.new("RGB", (32 + 64 + 128 + 128 + 128 + 6 * gap + 110, len(mults) * rowh + 26), NAVY)
    ds = ImageDraw.Draw(small)
    for c, t in zip([110, 110 + 32 + gap, 110 + 96 + 2 * gap, 110 + 224 + 3 * gap, 110 + 352 + 4 * gap],
                    ["32", "64", "128", "32 (x4 zoom)", "64 (x2 zoom)"]):
        ds.text((c, 2), t, fill=(150, 160, 170), font=font(15))
    for r, m in enumerate(mults):
        y0 = 26 + r * rowh
        ds.text((6, y0 + 50), f"x{m:g}\n({sw * m:.1f})", fill=(200, 210, 220), font=font(17))
        xx = 110
        ims = {}
        for sz in sizes:
            ims[sz] = render(svg_doc(d, sw * m, bg=navy_hex), sz).convert("RGB")
            small.paste(ims[sz], (xx, y0))
            xx += sz + gap
        small.paste(ims[32].resize((128, 128), Image.NEAREST), (xx, y0))
        xx += 128 + gap
        small.paste(ims[64].resize((128, 128), Image.NEAREST), (xx, y0))

    # edit close-ups: source above, trace below
    full = render(svg_doc(d, sw, bg=navy_hex), 1254).convert("RGB")
    srcfull = Image.open(SRC).convert("RGB")
    cw, R = 230, 85
    closeups = Image.new("RGB", (len(edits) * (cw + 12), 2 * cw + 30), (10, 18, 28))
    dc = ImageDraw.Draw(closeups)
    for i, e in enumerate(edits):
        c = (e["at"] + e["junction"]) / 2 if e["kind"] == "hairpin" else (e["a"] + e["b"]) / 2
        bb = tuple(int(v) for v in (c[0] - R, c[1] - R, c[0] + R, c[1] + R))
        x0 = i * (cw + 12)
        dc.text((x0, 2), f"edit {e['n']}", fill=edit_col, font=font(18))
        closeups.paste(srcfull.crop(bb).resize((cw, cw), Image.LANCZOS), (x0, 28))
        closeups.paste(full.crop(bb).resize((cw, cw), Image.LANCZOS), (x0, 28 + cw + 2))

    W = max(3 * P + 4 * pad, strip.width + 2 * pad, small.width + closeups.width + 4 * pad)
    Ht = pad + head + P + pad + head + strip.height + pad + head + max(small.height, closeups.height) + pad + 60
    sheet = Image.new("RGB", (W, Ht), (10, 18, 28))
    dd = ImageDraw.Draw(sheet)
    ft = font(24)
    xs = [pad, 2 * pad + P, 3 * pad + 2 * P]
    for x, im, t in zip(xs, [src, tr, ov], ["1  source (webp)", f"2  traced SVG (1 path, {len(segs)} cubics, w={sw:g})",
                                            "3  overlay: source grey, trace white, edits pink"]):
        dd.text((x, pad), t, fill=(230, 235, 240), font=ft)
        sheet.paste(im, (x, pad + head))
    y = pad + head + P + pad
    dd.text((pad, y), "4  progressive draw (one stroke, start -> end; orange dot = pen)", fill=(230, 235, 240), font=ft)
    sheet.paste(strip, (pad, y + head))
    y += head + strip.height + pad
    dd.text((pad, y), "5  small sizes on navy (stroke x1, x1.5, x2)", fill=(230, 235, 240), font=ft)
    sheet.paste(small, (pad, y + head))
    xc = pad + small.width + 3 * pad
    dd.text((xc, y), "6  edits close up (top: source, bottom: trace)", fill=(230, 235, 240), font=ft)
    sheet.paste(closeups, (xc, y + head))
    y += head + max(small.height, closeups.height) + 14
    legend = "   ".join(f"{e['n']}: " + ("free end " + fmt(e['at']) + " made a hairpin" if e['kind'] == 'hairpin' else e['label'])
                       for e in edits)
    dd.text((pad, y), "edits  " + legend + "     |  overlay: blue rings = sharp corners, cyan squares = self-crossings",
            fill=(255, 120, 190), font=font(18))
    OUT_PNG.parent.mkdir(exist_ok=True)
    sheet.save(OUT_PNG)
    print(f"wrote {OUT_PNG.relative_to(HERE)} {sheet.size}")


def dashed(dr, pts, scale, color, width, on=14, off=10):
    pts = resample(pts, 2.0) * scale
    s = arclen(pts)
    period = on + off
    seg = []
    for p_, sv in zip(pts, s):
        if (sv % period) < on:
            seg.append(tuple(p_))
        else:
            if len(seg) > 1:
                dr.line(seg, fill=color, width=width)
            seg = []
    if len(seg) > 1:
        dr.line(seg, fill=color, width=width)


def make_variants_sheet(R):
    navy_hex = "#%02x%02x%02x" % NAVY
    P, O, pad, head = 470, 300, 26, 36
    names = [("source", None), ("A  full drawing, ends hidden in rear-wing T", "A"),
             (f"B2  ends at beak, dagger beak{'  (default B)' if DEFAULT_B == 'B2' else ''}", "B2"),
             (f"B1  ends at beak tip, single-line beak{'  (default B)' if DEFAULT_B == 'B1' else ''}", "B1")]
    mask = load_mask()
    srcim = Image.open(SRC).convert("RGB")
    cols = []
    for title, v in names:
        col = Image.new("RGB", (P, head + P + 12 + O + 60), (10, 18, 28))
        dc = ImageDraw.Draw(col)
        dc.text((0, 4), title, fill=(230, 235, 240), font=font(19))
        if v is None:
            col.paste(srcim.resize((P, P), Image.LANCZOS), (0, head))
            dc.text((0, head + P + 16), "AI source: 3 free ends + 5 T-junctions", fill=(150, 160, 170), font=font(16))
        else:
            r = R[v]
            im = render(svg_doc(r["d"], r["sw"], bg=navy_hex), P).convert("RGB")
            dm = ImageDraw.Draw(im)
            for pt, c in ((r["dense"][0], (60, 230, 90)), (r["dense"][-1], (255, 170, 30))):
                x, y = pt * P / 1254
                dm.ellipse([x - 7, y - 7, x + 7, y + 7], fill=c)
            col.paste(im, (0, head))
            # overlay: source grey, trace white, removed red dashes
            S = 1254
            ov = Image.new("RGB", (S, S), NAVY)
            ov.paste(Image.new("RGB", (S, S), (80, 90, 104)), (0, 0), Image.fromarray((mask * 255).astype(np.uint8)))
            do = ImageDraw.Draw(ov)
            do.line([tuple(q) for q in r["dense"]], fill=(255, 255, 255), width=4)
            for rp in r["removed"]:
                dashed(do, rp, 1.0, (255, 50, 50), 9, on=22, off=14)
            for e in r["edits"]:
                c = (e["at"] + e["junction"]) / 2 if e["kind"] == "hairpin" else (e["a"] + e["b"]) / 2
                do.ellipse([c[0] - 55, c[1] - 55, c[0] + 55, c[1] + 55], outline=(255, 64, 160), width=7)
            for pt, c in ((r["dense"][0], (60, 230, 90)), (r["dense"][-1], (255, 170, 30))):
                do.ellipse([pt[0] - 22, pt[1] - 22, pt[0] + 22, pt[1] + 22], fill=c)
            col.paste(ov.resize((O, O), Image.LANCZOS), (0, head + P + 12))
            info = (f"{len(r['segs'])} cubics, IoU {r['iou']:.3f}\n{len(r['hits'])} crossings\n"
                    f"{len(r['edits'])} edits, {len(r['removed'])} removed")
            dc.text((O + 12, head + P + 20), info, fill=(200, 210, 220), font=font(16))
            dc.text((O + 12, head + P + 100), "green = start\norange = end\nred dashes = removed\npink = edits",
                    fill=(150, 160, 170), font=font(15))
        cols.append(col)
    b = R[DEFAULT_B]
    # progressive strip for default B
    nfr, fw = 8, 250
    strip = Image.new("RGB", (nfr * (fw + 10) - 10, fw), NAVY)
    sd = arclen(b["dense"])
    for i in range(nfr):
        frac = (i + 1) / nfr
        im = render(dash_svg(b["d"], b["sw"], b["L"] * b["k"], frac, bg=navy_hex), fw).convert("RGB")
        idx = min(int(np.searchsorted(sd, frac * sd[-1])), len(b["dense"]) - 1)
        x, y = b["dense"][idx] * fw / 1254
        ImageDraw.Draw(im).ellipse([x - 5, y - 5, x + 5, y + 5], fill=(255, 170, 30))
        ImageDraw.Draw(im).text((8, 6), f"{int(frac * 100)}%", fill=(180, 190, 200), font=font(17))
        strip.paste(im, (i * (fw + 10), 0))
    # small sizes for default B
    gap, rowh = 18, 128 + 30
    small = Image.new("RGB", (110 + 32 + 64 + 128 * 3 + 5 * gap, 3 * rowh + 26), NAVY)
    ds = ImageDraw.Draw(small)
    for c, t in zip([110, 110 + 32 + gap, 110 + 96 + 2 * gap, 110 + 224 + 3 * gap, 110 + 352 + 4 * gap],
                    ["32", "64", "128", "32 (x4 zoom)", "64 (x2 zoom)"]):
        ds.text((c, 2), t, fill=(150, 160, 170), font=font(15))
    for rr, m in enumerate([1.0, 1.5, 2.0]):
        y0 = 26 + rr * rowh
        ds.text((6, y0 + 50), f"x{m:g}\n({b['sw'] * m:.1f})", fill=(200, 210, 220), font=font(17))
        xx = 110
        ims = {}
        for sz in (32, 64, 128):
            ims[sz] = render(svg_doc(b["d"], b["sw"] * m, bg=navy_hex), sz).convert("RGB")
            small.paste(ims[sz], (xx, y0))
            xx += sz + gap
        small.paste(ims[32].resize((128, 128), Image.NEAREST), (xx, y0))
        xx += 128 + gap
        small.paste(ims[64].resize((128, 128), Image.NEAREST), (xx, y0))
    W = max(4 * P + 5 * pad, strip.width + 2 * pad)
    Ht = pad + cols[0].height + pad + head + strip.height + pad + head + small.height + pad
    sheet = Image.new("RGB", (W, Ht), (10, 18, 28))
    dd = ImageDraw.Draw(sheet)
    for i, c in enumerate(cols):
        sheet.paste(c, (pad + i * (P + pad), pad))
    y = pad + cols[0].height + pad
    dd.text((pad, y), f"{DEFAULT_B}: progressive draw (start -> end, orange dot = pen)", fill=(230, 235, 240), font=font(22))
    sheet.paste(strip, (pad, y + head))
    y += head + strip.height + pad
    dd.text((pad, y), f"{DEFAULT_B}: small sizes on navy (stroke x1, x1.5, x2)", fill=(230, 235, 240), font=font(22))
    sheet.paste(small, (pad, y + head))
    sheet.save(OUT_VARIANTS)
    print(f"wrote {OUT_VARIANTS.relative_to(HERE)} {sheet.size}")


def make_video(d, sw, L):
    fps, draw_s, hold_s = 30, 2.4, 0.6
    n_draw, n_hold = int(fps * draw_s), int(fps * hold_s)
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{VIEW}x{VIEW}",
           "-r", str(fps), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-movflags", "+faststart", str(OUT_MP4)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n_draw + n_hold):
        t = min(1.0, i / (n_draw - 1))
        ease = t * t * (3 - 2 * t)
        frac = 0.75 * t + 0.25 * ease      # constant speed with a slight ease in/out
        im = render(dash_svg(d, sw, L, frac, bg="#000000"), VIEW).convert("RGB")
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    proc.wait()
    print(f"wrote {OUT_MP4.relative_to(HERE)} ({n_draw + n_hold} frames)")


def configure(name):
    globals().update(VARIANTS[name])


if __name__ == "__main__":
    import sys
    arg = sys.argv[1] if len(sys.argv) > 1 else VARIANT
    if arg == "variants":
        results = {}
        for name in ("A", "B1", "B2"):
            configure(name)
            print(f"===== variant {name}")
            results[name] = main(write=(name != "A"))
        make_variants_sheet(results)
    else:
        configure(arg)
        main()
