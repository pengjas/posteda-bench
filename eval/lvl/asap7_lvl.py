# ASAP7 Layout-vs-Layout equivalence checker (KLayout batch).
#
#   GOLD=<orig.gds> GATE=<modified.gds> OUT=<verdict.json> [TIERS=1,2,3] klayout -b -r asap7_lvl.py
#
# Verdicts (all distinct, never folded into one another downstream):
#   PASS          the gate is equivalent to the gold on every check that ran
#   FAIL          at least one hard check found a difference
#   NA            the GOLD layout has no circuit at all (no instances, no nets with
#                 terminals) so circuit equivalence is undefined.  Reachable ONLY from
#                 gold-side counters, and only after Tier 0 has passed, so an emptied
#                 GATE can never be reported NA.
#   INDETERMINATE a hard check could not be evaluated (skipped by a size/budget cap).
#                 NOT evidence of equivalence.
#   ERROR         the checker could not run (unreadable input, internal exception).
#                 A verdict JSON is ALWAYS written, including for ERROR.
#
# Tier 0 geometry  : per-layer merged shape inventory + port-label multiset of the
#                    flattened top cell.  Always runs, needs no circuit, and is the only
#                    protection for the degenerate (circuit-free) L1/class1 tasks.
# Tier 1 structural: multiset of (master, position, rot, mirror) over the flattened
#                    instance tree.  QUANT_NM is a true nearest-neighbour tolerance.
#                    A lost or new master FAILs; a moved instance only WARNs (unless
#                    T1_MOVE_IS_FAIL=1), because tier 2 decides whether it still connects.
# Tier 2 connectivity: net graph, nets keyed by the SET OF (instance,pin) terminals they
#                    join, instances identified by exact placement (moved ones paired to
#                    their gold instance); per-master internal net fingerprints;
#                    per-master invariant device census (channel/fin/implant/Vt/well).
#                    Pin shapes (x/251) conduct so their labels reach the wire; a wire
#                    cut under a pin shape is caught by a separate geometric check.
# Tier 3 devices   : MOS3 extraction + per-master device counts + pya.NetlistComparer.
#                    ENFORCED on flat layouts, ADVISORY on hierarchical ones - see the
#                    T3 POLICY note below.
#
# Environment (defaults in brackets):
#   GOLD GATE OUT TIERS[1,2,3] THREADS[4] QUANT_NM[2] STRICT_FILL[0]
#   TOP_CELL[]  T1_MOVE_IS_FAIL[0]  AREA_KEEP[0.5]  CENSUS_AREA_TOL[0.25]
#   CENSUS_AREA_WARN[0.02]  T3_ENFORCE[auto]  T3_MAX_INST[3000000]  T3_MAX_DEV[20000]
#   T0_MAX_INST[300000]  SD_CONTACT[sdt]  LINK_SDT_V0[0]
import pya, os, sys, json, time, re
from collections import Counter, defaultdict

# ---------------------------------------------------------------- configuration
GOLD = os.environ.get("GOLD", ""); GATE = os.environ.get("GATE", "")
OUT  = os.environ.get("OUT", "lvl_verdict.json")
TIERS = set(int(x) for x in os.environ.get("TIERS", "1,2,3").split(",") if x.strip())
THREADS = int(os.environ.get("THREADS", "4"))
QNM  = float(os.environ.get("QUANT_NM", "2"))          # instance position TOLERANCE, nm
STRICT_FILL     = os.environ.get("STRICT_FILL", "0") == "1"
# move_cell is one of the benchmark's repair tools, so a moved instance is a FAIL only
# when tier 2 finds that its connections changed; T1_MOVE_IS_FAIL=1 fails every move.
T1_MOVE_IS_FAIL = os.environ.get("T1_MOVE_IS_FAIL", "0") == "1"
AREA_KEEP   = float(os.environ.get("AREA_KEEP", "0.5"))          # tier 0 per-layer area floor
CEN_FAIL    = float(os.environ.get("CENSUS_AREA_TOL", "0.25"))   # census area: hard fail above
CEN_WARN    = float(os.environ.get("CENSUS_AREA_WARN", "0.02"))  # census area: warn above
T3_ENFORCE  = os.environ.get("T3_ENFORCE", "auto").lower()
T3_MAX_INST = int(os.environ.get("T3_MAX_INST", "3000000"))   # largest task: 2,733,240
T3_MAX_DEV  = int(os.environ.get("T3_MAX_DEV", "20000"))
T0_MAX_INST = int(os.environ.get("T0_MAX_INST", "300000"))
WANT_TOP    = os.environ.get("TOP_CELL", "")
SD_CONTACT  = os.environ.get("SD_CONTACT", "sdt").lower()        # sdt | legacy
LINK_SDT_V0 = os.environ.get("LINK_SDT_V0", "0") == "1"
ALLOW_MULTI_TOP = os.environ.get("ALLOW_MULTI_TOP", "0") == "1"

# FILLER/DECAP are genuinely optional -> WARN bucket.  TAPCELL is the well/substrate
# tie: removing it is a latch-up hazard, so it belongs with the signal cells.
FILLER_RE = re.compile(r"^(FILLER|DECAP)", re.I)
COPY_RE   = re.compile(r"(?:\$\d+)+$")   # agents nest clones: "CELL$0", "CELL$0$0"

def norm_master(n):                # change_shape(change_in_cell=False) makes "CELL$0"
    return COPY_RE.sub("", n)

t0_clock = time.time()
res = {"gold": GOLD, "gate": GATE, "tiers": sorted(TIERS),
       "verdict_vocabulary": ["PASS", "FAIL", "NA", "INDETERMINATE", "ERROR"],
       "config": {"quant_nm": QNM, "strict_fill": STRICT_FILL,
                  "t1_move_is_fail": T1_MOVE_IS_FAIL, "area_keep": AREA_KEEP,
                  "census_area_tol": CEN_FAIL, "census_area_warn": CEN_WARN,
                  "t3_enforce": T3_ENFORCE, "sd_contact": SD_CONTACT,
                  "link_sdt_v0": LINK_SDT_V0, "allow_multi_top": ALLOW_MULTI_TOP}}

def write_out(rc=0):
    res["timing"] = res.get("timing", {})
    res["timing"]["total"] = round(time.time() - t0_clock, 2)
    try:
        open(OUT, "w").write(json.dumps(res, indent=1, sort_keys=True))
    except Exception:
        pass
    print("%s : %s  (%.1fs)" % (res.get("verdict", "ERROR"),
                                str(res.get("reason", ""))[:200],
                                res["timing"]["total"]))
    raise SystemExit(rc)

# ---------------------------------------------------------------- layer stack
COND = [("lig",16,0),("lisd",17,0),("sdt",88,0),("v0",18,0),("m1",19,0),("v1",21,0),
        ("m2",20,0),("v2",25,0),("m3",30,0),("v3",35,0),("m4",40,0),("v4",45,0),
        ("m5",50,0),("v5",55,0),("m6",60,0),("v6",65,0),("m7",70,0),("v7",75,0),
        ("m8",80,0),("v8",85,0),("m9",90,0),("v9",95,0)]
LINKS = [("lisd","sdt"),("lig","v0"),("lisd","v0"),("lig","lisd"),("lig","sdt"),
         ("v0","m1"),("m1","v1"),
         ("v1","m2"),("m2","v2"),("v2","m3"),("m3","v3"),("v3","m4"),("m4","v4"),
         ("v4","m5"),("m5","v5"),("v5","m6"),("m6","v6"),("v6","m7"),("m7","v7"),
         ("v7","m8"),("m8","v8"),("v8","m9"),("m9","v9")]
# Pin (x/251) and text (x/2) labels on every metal: some tasks name their I/O pins on
# M7 and their supplies on M8.
TXT  = [(19,251,"m1"),(20,251,"m2"),(30,251,"m3"),(40,251,"m4"),(50,251,"m5"),(60,251,"m6"),
        (70,251,"m7"),(80,251,"m8"),(90,251,"m9"),
        (19,2,"m1"),(20,2,"m2"),(30,2,"m3"),(40,2,"m4"),(50,2,"m5"),(60,2,"m6"),
        (70,2,"m7"),(80,2,"m8"),(90,2,"m9")]
# device-defining layers, censused per master inside tier 2
DEVL = {"nwell":(1,0), "fin":(2,0), "poly":(7,0), "gcut":(10,0), "active":(11,0),
        "nselect":(12,0), "pselect":(13,0), "slvt":(97,0), "lvt":(98,0)}

# ---------------------------------------------------------------- helpers
def pick_top(ly, want):
    """Pick the top cell BY NAME when we can.  Picking by max bbox lets a gate whose real
       top cell was emptied be compared against an unreferenced pristine copy."""
    tops = ly.top_cells()
    if not tops: return None, 0, "none"
    if want:
        for c in sorted(tops, key=lambda c: c.name):
            if c.name == want: return c, len(tops), "name"
    if len(tops) == 1: return tops[0], 1, "only"
    return max(tops, key=lambda c: (c.bbox().area(), c.name)), len(tops), "bbox"

def subtree_inst_count(top):
    """Flattened instance count under `top`, computed hierarchically (never enumerates
       the 2.5 M instances of MockArray)."""
    memo = {}
    def rec(cell):
        ci = cell.cell_index()
        if ci in memo: return memo[ci]
        memo[ci] = 0                       # cycle guard
        tot = 0
        for inst in cell.each_inst():
            n = inst.size if inst.is_regular_array() else 1
            tot += n * (1 + rec(inst.cell))
        memo[ci] = tot
        return tot
    return rec(top)

def cell_multiplicity(ly, top):
    """cell_index -> number of flattened occurrences under `top` (top itself counts 1)."""
    mult = defaultdict(int); mult[top.cell_index()] = 1
    order = []
    seen = set()
    def visit(cell):
        ci = cell.cell_index()
        if ci in seen: return
        seen.add(ci)
        for inst in cell.each_inst(): visit(inst.cell)
        order.append(ci)
    visit(top)
    for ci in reversed(order):             # parents before children
        c = ly.cell(ci); m = mult[ci]
        if not m: continue
        for inst in c.each_inst():
            n = inst.size if inst.is_regular_array() else 1
            mult[inst.cell.cell_index()] += m * n
    return mult

# ---------------------------------------------------------------- TIER 0
def tier0_inventory(ly, top, cheap):
    """Per-layer merged (shape count, area) of the flattened top cell.  This is the ONLY
       check that works on a layout with no circuit, and it is what stops
       'delete everything' from scoring a silent NA."""
    inv = {}
    if not cheap:
        for lidx in ly.layer_indexes():
            i = ly.get_info(lidx)
            r = pya.Region(pya.RecursiveShapeIterator(ly, top, lidx)); r.merge()
            if r.is_empty(): continue
            inv["%d/%d" % (i.layer, i.datatype)] = [r.count(), int(r.area())]
    else:
        mult = cell_multiplicity(ly, top)
        for lidx in ly.layer_indexes():
            i = ly.get_info(lidx); n = 0; a = 0
            for ci, m in sorted(mult.items()):
                if not m: continue
                sh = ly.cell(ci).shapes(lidx)
                if sh.is_empty(): continue
                r = pya.Region(sh); r.merge()
                n += m * r.count(); a += m * int(r.area())
            if n or a: inv["%d/%d" % (i.layer, i.datatype)] = [n, a]
    return inv

def tier0_labels(ly, top):
    """Multiset of port/label TEXT strings.  Deleting or duplicating a port label is a
       real circuit change; it must not be confused with a label sliding off its wire
       (that is a pure annotation artefact and only warns, see tier 2)."""
    out = Counter()
    for lay, dt, _m in TXT:
        li = ly.find_layer(lay, dt)
        if li is None: continue
        it = pya.RecursiveShapeIterator(ly, top, li)
        while not it.at_end():
            s = it.shape()
            if s.is_text(): out[("%d/%d" % (lay, dt), s.text.string)] += 1
            it.next()
    return out

# ---------------------------------------------------------------- extraction
def extract(gds, with_devices, want_top, cheap=False):
    ly = pya.Layout(); ly.read(gds)
    top, ntops, how = pick_top(ly, want_top)
    if top is None: return None
    l2n = pya.LayoutToNetlist(pya.RecursiveShapeIterator(ly, top, []))
    l2n.threads = THREADS
    def L(l, d, n):
        li = ly.find_layer(l, d)
        return l2n.make_polygon_layer(li, n) if li is not None else None
    R = {}
    for n, l, d in COND:
        r = L(l, d, n)
        if r is not None: R[n] = r
    polyr = L(7,0,"polyr"); gcut = L(10,0,"gcut"); act = L(11,0,"active"); nw = L(1,0,"nwell")
    poly = None
    if polyr is not None:
        # ASAP7: drawn gate stripes are chopped by the gate-cut layer.  poly-gcut is
        # the real electrical conductor;  using raw poly shorts the whole design.
        poly = (polyr - gcut) if gcut is not None else polyr.dup()
        l2n.register(poly, "poly"); R["poly"] = poly
    devices_ok = False
    if with_devices and poly is not None and act is not None:
        gate = poly & act; sd = act - poly
        nwr  = nw if nw is not None else pya.Region()
        pgate = gate & nwr; ngate = gate - nwr
        psd   = sd  & nwr; nsd   = sd  - nwr
        for r, n in ((pgate,"pgate"),(ngate,"ngate"),(psd,"psd"),(nsd,"nsd")): l2n.register(r, n)
        if not pgate.is_empty(): l2n.extract_devices(pya.DeviceExtractorMOS3Transistor("PMOS"),
                                                     {"SD":psd,"G":pgate,"P":poly})
        if not ngate.is_empty(): l2n.extract_devices(pya.DeviceExtractorMOS3Transistor("NMOS"),
                                                     {"SD":nsd,"G":ngate,"P":poly})
        R["psd"] = psd; R["nsd"] = nsd
        devices_ok = not (pgate.is_empty() and ngate.is_empty())
    # NOTE (load bearing): psd/nsd are in R before this loop, so they get their intra-layer
    # self-connect.  Without it device terminals come out '(null)' and combine_devices()
    # merges devices whose drains are two DIFFERENT floating nodes.
    for r in R.values(): l2n.connect(r)
    for a, b in LINKS:
        if a == "sdt" and b == "v0" and not LINK_SDT_V0: continue
        if a in R and b in R: l2n.connect(R[a], R[b])
    if LINK_SDT_V0 and "sdt" in R and "v0" in R: l2n.connect(R["sdt"], R["v0"])
    if "poly" in R and "lig" in R: l2n.connect(R["poly"], R["lig"])
    if devices_ok:
        if SD_CONTACT == "sdt":
            # Physical ASAP7 stack: active -> SDT(88/0) -> LISD(17/0) -> V0 -> M1.
            # Linking diffusion straight to LISD/V0 is a short cut that makes contact
            # deletion invisible.  No lisd fallback on purpose: when every sdt shape is
            # deleted the fallback would re-enable the masking path.
            for s in ("psd", "nsd"):
                if "sdt" in R: l2n.connect(R[s], R["sdt"])
        else:
            for s in ("psd", "nsd"):
                if "lisd" in R: l2n.connect(R[s], R["lisd"])
                if "v0"  in R: l2n.connect(R[s], R["v0"])
    # Pin shapes (x/251) are metal too: a top-level I/O pin can extend past the end of
    # its wire, and the pin's label sits on the pin shape.
    PIN = {}
    for n, l, d in COND:
        li = ly.find_layer(l, 251)
        if n.startswith("m") and n in R and li is not None:
            PIN[n] = l2n.make_polygon_layer(li, n + "_pin")
            l2n.connect(PIN[n]); l2n.connect(R[n], PIN[n])
    for lay, dt, met in TXT:
        li = ly.find_layer(lay, dt)
        if li is not None and met in R:
            t = l2n.make_text_layer(li, "t_%d_%d" % (lay, dt))
            l2n.connect(R[met], t)
            if met in PIN: l2n.connect(PIN[met], t)
    l2n.extract_netlist()
    return {"ly": ly, "top": top, "ntops": ntops, "top_pick": how,
            "l2n": l2n, "nl": l2n.netlist(), "dev": devices_ok,
            "census": device_census(ly, top, cheap)}

def pin_gaps(ly, top):
    """extract() lets pin shapes (x/251) conduct so that a label on a pin reaches its
       wire, but pins are not fabricated: a pin that spans a gap in the real metal (x/0)
       joins wires that are physically apart.  Returns {metal: [pins touching >= 2
       separate metal pieces, pins touching >= 3, ...]} (merged pins, flat), so the caller
       can tell a new gap under a pin from the gaps the original layout already has
       (drc_reasoning/L2/q4's macro pins span 18 nm gaps between the macro's wires and
       the top-level routes)."""
    out = {}
    halo = int(round(1.0 / ly.dbu))                  # 1 um of metal around each pin
    for n, l, d in COND:
        if not n.startswith("m"): continue
        lp = ly.find_layer(l, 251); lm = ly.find_layer(l, d)
        if lp is None or lm is None: continue
        pins = pya.Region(pya.RecursiveShapeIterator(ly, top, lp))
        if pins.is_empty(): continue
        pins.merge()
        it = pya.RecursiveShapeIterator(ly, top, lm); it.region = pins.sized(halo)
        metal = pya.Region(it); metal.merge()
        levels = []
        while len(levels) < 64:
            r = pins.interacting(metal, len(levels) + 2)
            if r.is_empty(): break
            levels.append(r)
        out[n] = levels
    return out

def new_pin_gaps(gold, gate, dbu):
    """Pins that touch more separate metal pieces in the gate than in the gold."""
    new = []
    for n in sorted(gate):
        for i, r in enumerate(gate[n]):
            g = gold.get(n, [])
            for p in (r - g[i] if i < len(g) else r).each():
                new.append("%s %s" % (n, p.bbox().to_dtype(dbu)))
    return sorted(set(new))

def flat_device_census(ly, top):
    """The per-master census is blind to device-layer geometry drawn at the TOP level over
       an instantiated master (a top-level GCUT that kills a gate, a top-level NWELL that
       swallows an NMOS).  One extra flattened entry closes that."""
    def RG(k):
        l, d = DEVL[k]
        li = ly.find_layer(l, d)
        if li is None: return pya.Region()
        r = pya.Region(pya.RecursiveShapeIterator(ly, top, li)); r.merge(); return r
    rp, rg, ra, rf = RG("poly"), RG("gcut"), RG("active"), RG("fin")
    nw, ns, ps = RG("nwell"), RG("nselect"), RG("pselect")
    lvt, slvt = RG("lvt"), RG("slvt")
    if rp.is_empty() and ra.is_empty(): return None
    pe = rp - rg
    ch = pe & ra; sd = ra - pe
    chp = ch & nw; chn = ch - nw
    ent = {}
    for nm, r in (("ch", ch), ("chp", chp), ("chn", chn),
                  ("chp_nsel", chp & ns), ("chp_psel", chp & ps),
                  ("chn_nsel", chn & ns), ("chn_psel", chn & ps),
                  ("fin_ch", rf & ch), ("fin_sd", rf & sd),
                  ("ch_lvt", ch & lvt), ("ch_slvt", ch & slvt)):
        r2 = r.dup(); r2.merge()
        ent[nm + "_n"] = r2.count(); ent[nm + "_a"] = int(r2.area())
    return json.dumps(ent, sort_keys=True)

def device_census(ly, top, cheap=False):
    """Per-master INVARIANT device census.  Everything that decides what the transistor
       IS - channel, fin under the channel (= W), implant polarity, Vt flavour, well -
       restricted to the channel/diffusion so it cannot fire on unrelated layer edits.
       Aggregated as a SET keyed by the normalised master name so a '$0' clone can never
       silently overwrite (and thereby hide damage in) its original."""
    used = set()
    def walk(c):
        ci = c.cell_index()
        if ci in used: return
        used.add(ci)
        for i in c.each_inst(): walk(i.cell)
    walk(top)
    out = {}
    idx = {}
    for k, (l, d) in DEVL.items():
        idx[k] = ly.find_layer(l, d)
    # the TOP cell is censused too: a flat std-cell task has all its devices there, and a
    # hierarchical top with no device layers is dropped by the emptiness guard below.
    for c in ly.each_cell():
        if c.cell_index() not in used: continue
        def RG(k):
            li = idx.get(k)
            return pya.Region(c.shapes(li)) if li is not None else pya.Region()
        rp, rg, ra, rf = RG("poly"), RG("gcut"), RG("active"), RG("fin")
        nw, ns, ps     = RG("nwell"), RG("nselect"), RG("pselect")
        lvt, slvt      = RG("lvt"), RG("slvt")
        if rp.is_empty() and ra.is_empty(): continue
        pe = rp - rg
        ch = pe & ra              # transistor channels
        sd = ra - pe              # source/drain diffusion
        chp = ch & nw; chn = ch - nw
        ent = {}
        for nm, r in (("ch", ch), ("chp", chp), ("chn", chn),
                      ("chp_nsel", chp & ns), ("chp_psel", chp & ps),
                      ("chn_nsel", chn & ns), ("chn_psel", chn & ps),
                      ("fin_ch", rf & ch), ("fin_sd", rf & sd),
                      ("ch_lvt", ch & lvt), ("ch_slvt", ch & slvt)):
            r2 = r.dup(); r2.merge()
            ent[nm + "_n"] = r2.count(); ent[nm + "_a"] = int(r2.area())
        out.setdefault(norm_master(c.name), set()).add(json.dumps(ent, sort_keys=True))
    if not cheap:
        fe = flat_device_census(ly, top)
        if fe is not None: out.setdefault("__FLATTENED__", set()).add(fe)
    return {k: sorted(v) for k, v in out.items()}

def census_compare(A, B):
    """counts are structural -> exact.  areas move a few percent for ANY legal edge nudge
       (measured +4.9% for a 4 nm active widen) -> generous relative tolerance, warn in
       between, hard fail only on gross loss."""
    hard = {}; soft = {}
    for k in sorted(set(A) | set(B)):
        a, b = A.get(k), B.get(k)
        if a is None or b is None or len(a) != len(b):
            hard[k] = [a, b]; continue
        bad = None; drift = None
        for sa, sb in zip(a, b):
            da, db = json.loads(sa), json.loads(sb)
            for f in sorted(set(da) | set(db)):
                x, y = da.get(f, 0), db.get(f, 0)
                if f.endswith("_n"):
                    if x != y: bad = "%s %s->%s" % (f, x, y); break
                else:
                    m = max(abs(x), abs(y), 1)
                    rel = abs(x - y) / float(m)
                    if rel > CEN_FAIL: bad = "%s %s->%s (%.0f%%)" % (f, x, y, 100 * rel); break
                    if rel > CEN_WARN and drift is None: drift = "%s %.1f%%" % (f, 100 * rel)
            if bad: break
        if bad: hard[k] = bad
        elif drift: soft[k] = drift
    return hard, soft

# ---------------------------------------------------------------- tier 1
def inst_counter(ly, top):
    """Flattened instance multiset.  Positions are exact integer PICOMETRES so gold and
       gate remain comparable even if their dbu differs; the QUANT_NM tolerance is applied
       afterwards as a nearest-neighbour pairing, never as a rounding grid."""
    out = Counter()
    scale = ly.dbu * 1e6                      # dbu -> pm
    def walk(cell, tr, depth):
        for inst in cell.each_inst():
            base = inst.trans
            na, nb = (inst.na, inst.nb) if inst.is_regular_array() else (1, 1)
            for i in range(na):
                for j in range(nb):
                    off = pya.Trans(inst.a * i + inst.b * j) if inst.is_regular_array() else pya.Trans()
                    tt = tr * off * base
                    out[(norm_master(inst.cell.name),
                         int(round(tt.disp.x * scale)), int(round(tt.disp.y * scale)),
                         tt.rot, bool(tt.is_mirror()))] += 1
                    if depth < 8 and inst.cell.child_cells() > 0: walk(inst.cell, tt, depth + 1)
    walk(top, pya.Trans(), 0)
    return out

def tolerate_moves(miss, extr, tol_pm):
    """Pair the residual missing/extra instances of the same (master,rot,mirror) by nearest
       neighbour and drop pairs within tol.  Monotonic in tol, unlike a rounding grid."""
    if tol_pm <= 0 or not miss or not extr: return Counter(), Counter(), 0
    bck = defaultdict(list)
    for k in sorted(extr):
        for _ in range(extr[k]): bck[(k[0], k[3], k[4])].append([k[1], k[2], False])
    rm_m = Counter(); rm_e = Counter(); worst = 0
    for k in sorted(miss):
        cands = bck.get((k[0], k[3], k[4]), [])
        for _ in range(miss[k]):
            best = None; bd = None
            for c in cands:
                if c[2]: continue
                d = max(abs(c[0] - k[1]), abs(c[1] - k[2]))
                if bd is None or d < bd: bd, best = d, c
            if best is not None and bd <= tol_pm:
                best[2] = True; rm_m[k] += 1
                rm_e[(k[0], best[0], best[1], k[3], k[4])] += 1
                worst = max(worst, bd)
    return rm_m, rm_e, worst

# ---------------------------------------------------------------- tier 2
def _pm(v_um):                     # netlist transformations are in MICRONS -> picometres
    return int(round(v_um * 1e6))

def top_elements(nl, top_name):
    """Every subcircuit and device of the top circuit with its EXACT placement:
       {("S"|"D", id): (master or "DEV:<class>", x_pm, y_pm, (angle, mirror))}.
       Positions must be exact: rounded to a coarse grid, same-master instances that
       share a grid square become one identity (85% of the top-level instances of gcd
       and aes_cipher_top share a 1 um square), so nets swapped between them compare
       equal, and a nm-scale move across a rounding boundary reads as a rewiring."""
    out = {}
    c = nl.circuit_by_name(top_name)
    if c is None: return out
    def orient(t): return (int(round(t.angle)) % 360, bool(t.is_mirror()))
    for sc in c.each_subcircuit():
        t = sc.trans
        out[("S", sc.id())] = (norm_master(sc.circuit_ref().name),
                               _pm(t.disp.x), _pm(t.disp.y), orient(t))
    for d in c.each_device():
        t = d.trans
        out[("D", d.id())] = ("DEV:" + d.device_class().name,
                              _pm(t.disp.x), _pm(t.disp.y), orient(t))
    return out

def pair_elements(gold, gate, budget=50000000):
    """Give every gate element the identity of the gold element it stands for.  Exact
       placement matches first; the rest pair by nearest neighbour among unmatched gold
       elements of the same master and orientation, so a moved cell (move_cell) or a
       device whose reference point shifted with a legal geometry edit keeps its
       identity, and tier 2 judges only what it connects to.  Whether moves are
       allowed at all is tier 1's policy (T1_MOVE_IS_FAIL).  An element left unpaired
       keeps its own placement, which no gold element has, so its nets differ.
       Returns ({gate_element: key}, n_paired_by_move, max_move_pm, budget_exhausted)."""
    avail = Counter(gold.values())
    keymap, rest = {}, []
    for eid in sorted(gate, key=lambda e: (gate[e], e)):
        k = gate[eid]
        if avail[k] > 0:
            avail[k] -= 1; keymap[eid] = k
        else:
            rest.append(eid)
    pool = defaultdict(list)
    for k in sorted(avail):
        for _ in range(avail[k]): pool[(k[0], k[3])].append([k[1], k[2], False])
    n_paired = 0; worst = 0; work = 0; exhausted = False
    for eid in rest:
        k = gate[eid]
        cands = pool.get((k[0], k[3]), [])
        work += len(cands)
        if work > budget:          # mass damage: pairing is moot, the nets differ anyway
            exhausted = True; keymap[eid] = k; continue
        best = None; bd = None
        for c in cands:
            if c[2]: continue
            d = max(abs(c[0] - k[1]), abs(c[1] - k[2]))
            if bd is None or d < bd: bd, best = d, c
        if best is None:
            keymap[eid] = k
        else:
            best[2] = True; keymap[eid] = (k[0], best[0], best[1], k[3])
            n_paired += 1; worst = max(worst, bd)
    return keymap, n_paired, worst, exhausted

def net_signatures(nl, top_name, keymap=None):
    """Nets of the top circuit keyed by the SET OF (element,pin) terminals they join.
       Completely independent of how the net is routed -> tolerant of any legal DRC fix.
       An element is identified by its exact placement (see top_elements), or, on the
       gate side, by the gold placement pair_elements matched it to (keymap)."""
    c = nl.circuit_by_name(top_name)
    if c is None: return [], []
    own = top_elements(nl, top_name)
    ident = keymap if keymap is not None else own
    sigs, named = [], []
    for net in c.each_net():
        terms = []
        for sp in net.each_subcircuit_pin():
            sc = sp.subcircuit(); pin = sp.pin()
            # Pin IDs are assigned by the extractor and get RENUMBERED by any edit inside
            # the master, so "#<id>" is not a stable identity.  Identify an anonymous pin
            # by the DEGREE of the master-internal net behind it, which is invariant.
            nm = pin.name()
            if not nm:
                n2 = sc.circuit_ref().net_for_pin(pin.id())
                nm = ("#anon" if n2 is None else
                      "#anon:%d,%d,%d" % (n2.pin_count(), n2.terminal_count(),
                                          n2.subcircuit_pin_count()))
            e = ident.get(("S", sc.id())) or own[("S", sc.id())]
            terms.append((e[0], e[1], e[2], nm))
        for dv in net.each_terminal():
            d = dv.device()
            e = ident.get(("D", d.id())) or own[("D", d.id())]
            terms.append((e[0], e[1], e[2], dv.terminal_def().name))
        if not terms: continue
        terms.sort()
        sigs.append(tuple(terms))
        if net.name: named.append((net.name, tuple(terms)))
    return sigs, named

def master_fingerprints(nl, top_name, devices_extracted):
    """Per-cell-master fingerprint of the INTERNAL net graph.  Needed because the
       top-level (instance,pin) signature is blind to edits inside a cell master.
       Aggregated as a SET so a '$0' clone cannot overwrite its original."""
    fp = {}
    for c in nl.each_circuit():
        if c.name == top_name: continue
        names = []; anon = 0
        for i in range(c.pin_count()):
            p = c.pin_by_id(i)
            nm = p.name() if p is not None else None
            if nm: names.append(nm)
            else: anon += 1
        pins = sorted(names) + ["#anon"] * anon      # renumber-invariant
        degs = []
        for n in c.each_net():
            degree = (n.pin_count(), n.terminal_count(), n.subcircuit_pin_count())
            # Separating dummy poly from a contact can leave an isolated fragment.
            # Only trust zero terminal counts when devices were extracted on both sides.
            if devices_extracted and not any(degree) and not n.name:
                continue
            degs.append(degree)
        key = json.dumps({"pins": pins, "n_nets": len(degs),
                          "deg": sorted(degs)}, sort_keys=True)
        fp.setdefault(norm_master(c.name), set()).add(key)
    return {k: sorted(v) for k, v in fp.items()}

def unique_named_nets(nl, top_name):
    """Return only unambiguous top-level labels for the LVS comparison."""
    top = nl.circuit_by_name(top_name)
    if top is None:
        return {}
    nets = {}
    for net in top.each_net():
        name = net.name
        if name:
            nets[name] = net if name not in nets else None
    return {name: net for name, net in nets.items() if net is not None}

def device_summary(nl):
    per = {}
    for c in nl.each_circuit():
        cnt = Counter()
        for d in c.each_device(): cnt[d.device_class().name] += 1
        if cnt:
            per.setdefault(norm_master(c.name), set()).add(tuple(sorted(cnt.items())))
    return {k: sorted(v) for k, v in per.items()}

def dangling(nl, top_name):
    c = nl.circuit_by_name(top_name)
    if c is None: return []
    return sorted(n.name for n in c.each_net()
                  if n.name and n.subcircuit_pin_count() == 0 and n.terminal_count() == 0)

# ================================================================== main
try:
    if not GOLD or not GATE:
        res.update(verdict="ERROR", reason="GOLD and GATE must both be set"); write_out(2)

    fail = []; warn = []; skipped_hard = []; advisory = []

    # ---- prescan: pick tops by NAME, size the problem ------------------------
    lyA0 = pya.Layout(); lyA0.read(GOLD)
    topA0, ntA, howA = pick_top(lyA0, WANT_TOP)
    if topA0 is None:
        res.update(verdict="ERROR", reason="gold layout has no cells"); write_out(1)
    gold_top_name = topA0.name
    want_gate = WANT_TOP or gold_top_name
    lyB0 = pya.Layout(); lyB0.read(GATE)
    topB0, ntB, howB = pick_top(lyB0, want_gate)
    if topB0 is None:
        res.update(verdict="FAIL", reason="T0 gate layout has no cells at all"); write_out(0)
    nA = subtree_inst_count(topA0); nB = subtree_inst_count(topB0)
    flat = (topA0.child_cells() == 0) or (topB0.child_cells() == 0)
    res["top_gold"] = topA0.name; res["top_gate"] = topB0.name
    res["n_top_cells_gold"] = ntA; res["n_top_cells_gate"] = ntB
    res["top_pick_gold"] = howA; res["top_pick_gate"] = howB
    res["layout_is_flat"] = bool(flat)
    res["flat_instance_count"] = {"gold": nA, "gate": nB}
    res["top_cell_names_gate"] = sorted(c.name for c in lyB0.top_cells())[:8]
    if ntB > ntA:
        # The ASAP7 DRC deck itself aborts on a multi-top layout ("The layout has multiple
        # top cells"), and a parentless twin is how a damaged clone hides from tier 1/2.
        (warn if ALLOW_MULTI_TOP else fail).append(
            "T0 gate has %d top cells, gold has %d (the ASAP7 DRC deck refuses multi-top "
            "layouts): %s" % (ntB, ntA, res["top_cell_names_gate"][:5]))
    elif ntB > 1:
        warn.append("T0 gate has %d top cells: %s" % (ntB, res["top_cell_names_gate"][:5]))
    if howB == "bbox":
        warn.append("T0 gate top cell '%s' does not match the gold top cell '%s'; picked by bbox"
                    % (topB0.name, gold_top_name))

    # ---- TIER 0 : geometry inventory (always runs, needs no circuit) ---------
    cheap = max(nA, nB) > T0_MAX_INST
    invA = tier0_inventory(lyA0, topA0, cheap); invB = tier0_inventory(lyB0, topB0, cheap)
    lblA = tier0_labels(lyA0, topA0);           lblB = tier0_labels(lyB0, topB0)
    t0f = []
    for k in sorted(invA):
        if k not in invB:
            t0f.append("layer %s vanished (gold had %d shape(s), %d dbu^2)" % (k, invA[k][0], invA[k][1]))
        elif invA[k][1] > 0 and invB[k][1] < AREA_KEEP * invA[k][1]:
            t0f.append("layer %s lost %.0f%% of its area (%d -> %d dbu^2)"
                       % (k, 100.0 * (1 - invB[k][1] / float(invA[k][1])), invA[k][1], invB[k][1]))
    lbl_lost = sorted(k for k in (lblA - lblB))
    lbl_added = sorted(k for k in (lblB - lblA))
    res["t0"] = {"mode": "hierarchical" if cheap else "flat",
                 "layers_gold": len(invA), "layers_gate": len(invB),
                 "layers_vanished": sorted(k for k in invA if k not in invB),
                 "layers_new": sorted(k for k in invB if k not in invA),
                 "area_keep": AREA_KEEP, "violations": t0f[:8],
                 "labels_gold": sum(lblA.values()), "labels_gate": sum(lblB.values()),
                 "label_texts_lost": [list(k) for k in lbl_lost[:8]],
                 "label_texts_added": [list(k) for k in lbl_added[:8]]}
    if t0f:
        fail.append("T0 geometry inventory: %s" % "; ".join(t0f[:3]))
    if lbl_lost or lbl_added:
        fail.append("T0 port label text multiset changed: %d lost %s, %d added %s"
                    % (len(lbl_lost), [list(k) for k in lbl_lost[:3]],
                       len(lbl_added), [list(k) for k in lbl_added[:3]]))
    del lyA0, lyB0

    # ---- tier 3 policy ------------------------------------------------------
    # T3 POLICY (measured when the checker was validated for the paper rebuttal):
    #   * over 345 real agent replays tier 3 is the SOLE cause of 4 FAILs and all 4 are
    #     the master-clone artefact = false positives; true positives from tier 3 alone: 0.
    #   * over a 145-pair fault corpus tier 3 changed exactly 1 verdict (gcd delnwell) and
    #     that came from the per-master DEVICE COUNT check, which the tier-2 invariant
    #     device census now also catches.  pya.NetlistComparer was never the sole failing
    #     check (0/145, 0/345).
    #   * cost: +15..36% typically, +101% on aes_cipher_top, 17.8x on MockArray.
    #   => ENFORCED on FLAT layouts, where tier 3 is cheap and is the only device-level
    #      netlist comparison.  ADVISORY on hierarchical layouts.
    t3_size_skip = (max(nA, nB) > T3_MAX_INST)
    if T3_ENFORCE in ("auto", ""): t3_hard = bool(flat)
    elif T3_ENFORCE in ("1", "true", "yes", "always"): t3_hard = True
    else: t3_hard = False
    run_t3 = (3 in TIERS) and not t3_size_skip
    if (3 in TIERS) and t3_size_skip:
        msg = ("T3 skipped: %d flattened instances exceeds T3_MAX_INST=%d"
               % (max(nA, nB), T3_MAX_INST))
        (skipped_hard if t3_hard else advisory).append(msg)
        warn.append(msg)
    need_dev = run_t3 or (2 in TIERS and flat)
    res["tier2_used_device_terminals"] = bool(need_dev)
    res["auto_device_extraction"] = bool(flat)
    res["t3_policy"] = {"requested": 3 in TIERS, "ran": bool(run_t3),
                        "enforced": bool(t3_hard and run_t3),
                        "mode": "hard" if t3_hard else "advisory"}

    # ---- extraction ---------------------------------------------------------
    A = extract(GOLD, need_dev, WANT_TOP, cheap); tA = time.time()
    B = extract(GATE, need_dev, want_gate, cheap); tB = time.time()
    res["timing"] = {"extract_gold": round(tA - t0_clock, 2), "extract_gate": round(tB - tA, 2)}
    if A is None or B is None:
        res.update(verdict="ERROR", reason="layout has no cells"); write_out(1)
    lyA, topA, nlA, cenA = A["ly"], A["top"], A["nl"], A["census"]
    lyB, topB, nlB, cenB = B["ly"], B["top"], B["nl"], B["census"]

    # degeneracy is decided from the GOLD extraction ONLY, and independently of TIERS,
    # so NA can never be produced by an emptied GATE or by a restricted tier selection.
    sigA_all, namA_all = net_signatures(nlA, topA.name)
    n_inst_gold = subtree_inst_count(topA)
    degenerate = (n_inst_gold == 0 and len(sigA_all) == 0)
    # A FLAT gold has no subcircuits, so its net terminals come ONLY from device
    # extraction.  With devices off (e.g. TIERS=0 or TIERS=1) a flat std cell looks
    # identical to a circuit-free layout: 0 instances, 0 terminal-bearing nets.  In
    # that case degeneracy is NOT established - we simply did not look - so the
    # honest verdict is INDETERMINATE, never NA and never PASS.
    degeneracy_unproven = bool(degenerate and flat and not need_dev)
    if degeneracy_unproven:
        degenerate = False
        skipped_hard.append("degeneracy undecidable: gold layout is flat and device "
                            "extraction was disabled by TIERS=%s (a flat std cell and a "
                            "circuit-free layout are indistinguishable without it)"
                            % ",".join(str(t) for t in sorted(TIERS)))
    res["degenerate"] = bool(degenerate)
    res["degeneracy_unproven"] = degeneracy_unproven
    res["degenerate_basis"] = {"n_inst_gold": n_inst_gold, "n_nets_gold": len(sigA_all),
                               "device_extraction": bool(need_dev), "flat": bool(flat)}

    # ---- Tier 1 : structural / instance level -------------------------------
    if 1 in TIERS:
        iA, iB = inst_counter(lyA, topA), inst_counter(lyB, topB)
        def split(c):
            f = Counter({k: v for k, v in c.items() if FILLER_RE.match(k[0])})
            s = Counter({k: v for k, v in c.items() if not FILLER_RE.match(k[0])})
            return f, s
        fA, sA = split(iA); fB, sB = split(iB)
        missing = sA - sB; extra = sB - sA
        TOL_PM = int(round(QNM * 1000.0))
        rm_m, rm_e, worst = tolerate_moves(missing, extra, TOL_PM)
        missing = missing - rm_m; extra = extra - rm_e
        mcA = Counter(k[0] for k in sA.elements()); mcB = Counter(k[0] for k in sB.elements())
        mc_lost = mcA - mcB; mc_new = mcB - mcA
        res["t1"] = {"n_inst_gold": sum(iA.values()), "n_inst_gate": sum(iB.values()),
                     "masters_gold": len(set(k[0] for k in iA)),
                     "masters_gate": len(set(k[0] for k in iB)),
                     "signal_inst_missing": sum(missing.values()),
                     "signal_inst_extra": sum(extra.values()),
                     "fill_inst_delta": sum((fB - fA).values()) - sum((fA - fB).values()),
                     "examples_missing": [list(k) for k in sorted(missing)[:5]],
                     "examples_extra": [list(k) for k in sorted(extra)[:5]],
                     "master_multiset_changed": bool(mc_lost or mc_new),
                     "displacement_only": bool((missing or extra) and not (mc_lost or mc_new)),
                     "tolerance": {"quant_nm": QNM, "tol_pm": TOL_PM,
                                   "tolerated_pairs": sum(rm_m.values()),
                                   "max_tolerated_displacement_nm": round(worst / 1000.0, 4)}}
        if mc_lost or mc_new:
            fail.append("T1 cell-master multiset changed: lost %s new %s"
                        % (dict(sorted(mc_lost.items())[:4]), dict(sorted(mc_new.items())[:4])))
        elif missing or extra:
            n = max(sum(missing.values()), sum(extra.values()))
            (fail if T1_MOVE_IS_FAIL else warn).append("T1 %d signal cell instance(s) moved/removed" % n)
        if (fA - fB) or (fB - fA):
            (fail if STRICT_FILL else warn).append(
                "T1 filler/decap instances changed by %d" % (sum((fA - fB).values()) + sum((fB - fA).values())))

    # ---- Tier 2 : connectivity only -----------------------------------------
    if 2 in TIERS:
        sA2, nA2 = sigA_all, namA_all
        keymap, n_moved, max_move, pair_cut = pair_elements(top_elements(nlA, topA.name),
                                                            top_elements(nlB, topB.name))
        sB2, nB2 = net_signatures(nlB, topB.name, keymap)
        cA, cB = Counter(sA2), Counter(sB2)
        lost = cA - cB; new = cB - cA
        dA, dB = dict(nA2), dict(nB2)
        lbl_bad = sorted(k for k in set(dA) & set(dB) if dA[k] != dB[k])
        lbl_detached = sorted(set(dA) - set(dB)); lbl_attached = sorted(set(dB) - set(dA))
        res["t2"] = {"nets_gold": len(sA2), "nets_gate": len(sB2),
                     "nets_lost": sum(lost.values()), "nets_new": sum(new.values()),
                     "named_gold": len(dA), "named_gate": len(dB),
                     "terminal_key": "exact placement; moved elements paired to gold by nearest neighbour",
                     "elements_paired_by_move": n_moved,
                     "max_paired_move_nm": round(max_move / 1000.0, 3),
                     "labelled_nets_changed": lbl_bad[:10],
                     "labels_lost": lbl_detached[:10], "labels_new": lbl_attached[:10]}
        if pair_cut:
            warn.append("T2 move pairing stopped at its work budget; elements left unpaired")
        if lost or new:
            ex = [list(t) for t in sorted(lost)[:1] for t in [t[:4]]]
            fail.append("T2 net topology changed: %d net(s) lost, %d net(s) new (e.g. terminals %s)"
                        % (sum(lost.values()), sum(new.values()), ex))
        # A label present on BOTH sides that has moved to a different terminal set is a
        # real rewiring -> FAIL.  A label that is still in the GDS (tier 0 proves that) but
        # no longer sits on any conductor is an ANNOTATION artefact: trimming a wire by
        # 26 nm slides the metal off the anchor without changing one connection -> WARN.
        if lbl_bad: fail.append("T2 labelled net(s) rewired: %s" % lbl_bad[:5])
        if lbl_detached: warn.append("T2 label(s) no longer on any connected net: %s" % lbl_detached[:5])
        if lbl_attached: warn.append("T2 label(s) newly attached to a net: %s" % lbl_attached[:5])
        devices_extracted = A["dev"] and B["dev"]
        fpA = master_fingerprints(nlA, topA.name, devices_extracted)
        fpB = master_fingerprints(nlB, topB.name, devices_extracted)
        mdiff = {k: [fpA.get(k), fpB.get(k)] for k in sorted(set(fpA) | set(fpB))
                 if fpA.get(k) != fpB.get(k)}
        res["t2"]["masters_changed"] = sorted(mdiff)[:10]
        if mdiff:
            d0 = sorted(mdiff)[0]
            fail.append("T2 internal connectivity of cell master(s) changed: %s (e.g. %s %s -> %s)"
                        % (sorted(mdiff)[:4], d0, str(fpA.get(d0))[:160], str(fpB.get(d0))[:160]))
        chard, csoft = census_compare(cenA, cenB)
        res["t2"]["census_mode"] = "per-master+flattened" if not cheap else "per-master"
        res["t2"]["channel_census_changed"] = {k: chard[k] for k in sorted(chard)[:8]}
        res["t2"]["channel_census_area_drift"] = {k: csoft[k] for k in sorted(csoft)[:8]}
        if chard:
            fail.append("T2 device census (channel/fin/implant/Vt/well) changed in %s"
                        % {k: chard[k] for k in sorted(chard)[:3]})
        if csoft:
            warn.append("T2 device census area drift in %s" % sorted(csoft)[:3])
        dgA, dgB = dangling(nlA, topA.name), dangling(nlB, topB.name)
        res["t2"]["floating_named_gold"] = dgA[:10]; res["t2"]["floating_named_gate"] = dgB[:10]
        newfloat = sorted(set(dgB) - set(dgA))
        if newfloat:
            fail.append("T2 label(s) now on a net with no terminal (open): %s" % newfloat[:5])
        # Pin shapes conduct in extract(), so a wire cut entirely inside its pin still
        # looks connected there.  Catch it geometrically.
        pgA = pin_gaps(lyA, topA); pgB = pin_gaps(lyB, topB)
        pg_new = new_pin_gaps(pgA, pgB, lyB.dbu)
        res["t2"]["pins_over_gaps_gold"] = sum(v[0].count() for v in pgA.values() if v)
        res["t2"]["pins_over_new_gaps"] = pg_new[:10]
        if pg_new:
            fail.append("T2 wire(s) cut under a pin shape (pins are not fabricated, so the "
                        "metal is open): %d pin(s), e.g. %s" % (len(pg_new), pg_new[:3]))

    # ---- Tier 3 : device level LVS ------------------------------------------
    if run_t3:
        t3f = []
        dsA, dsB = device_summary(nlA), device_summary(nlB)
        def dtot(ds): return sum(n for vs in ds.values() for v in vs for _, n in v)
        pmd = {k: [dsA.get(k), dsB.get(k)] for k in sorted(set(dsA) | set(dsB))
               if dsA.get(k) != dsB.get(k)}
        ndev = max(dtot(dsA), dtot(dsB))
        res["t3"] = {"devices_gold": dtot(dsA), "devices_gate": dtot(dsB),
                     "per_master_delta": {k: pmd[k] for k in sorted(pmd)}}
        nulls = 0
        for nl_ in (nlA, nlB):
            for c in nl_.each_circuit():
                for d in c.each_device():
                    for td in d.device_class().terminal_definitions():
                        if d.net_for_terminal(td.id()) is None: nulls += 1
        res["t3"]["null_terminals"] = nulls
        if nulls: t3f.append("T3 %d device terminal(s) extracted as null" % nulls)
        if pmd:
            t3f.append("T3 device count per cell master changed: %s"
                       % {k: pmd[k] for k in sorted(pmd)[:3]})
        if ndev > T3_MAX_DEV:
            msg = "T3 NetlistComparer skipped: %d devices exceeds T3_MAX_DEV=%d" % (ndev, T3_MAX_DEV)
            res["t3"]["comparer_skipped"] = msg
            (skipped_hard if t3_hard else advisory).append(msg); warn.append(msg)
        else:
            cmp_ = pya.NetlistComparer()
            cmp_.dont_consider_net_names = False
            for nl_ in (nlA, nlB):
                nl_.combine_devices(); nl_.make_top_level_pins(); nl_.purge()
            # Transistor W/L are GEOMETRY and a legal DRC fix is allowed to change
            # geometry; tier 2's census already checks the geometry, with a diagnostic.
            for nl_ in (nlA, nlB):
                for dc in nl_.each_device_class():
                    try:
                        for pd_ in dc.parameter_definitions(): dc.enable_parameter(pd_.name, False)
                    except Exception: pass
            # NetlistComparer matches circuits BY NAME.  change_shape(change_in_cell=False)
            # clones a master to "CELL$0", which then has no partner in the golden netlist
            # and the whole comparison fails even for a byte-identical clone.  Dissolve the
            # clone family on BOTH sides so the netlists stay structurally symmetric.
            cloned = set()
            for nl_ in (nlA, nlB):
                for c in nl_.each_circuit():
                    if norm_master(c.name) != c.name: cloned.add(norm_master(c.name))
            res["t3"]["cloned_masters_flattened"] = sorted(cloned)
            if cloned:
                for nl_, tn in ((nlA, topA.name), (nlB, topB.name)):
                    for c in [c for c in nl_.each_circuit()
                              if norm_master(c.name) in cloned and c.name != tn]:
                        nl_.flatten_circuit(c)
            # Symmetric outputs can have several valid graph matches. Require a
            # name-preserving match rather than rejecting an arbitrary permutation.
            namedA = unique_named_nets(nlA, topA.name)
            namedB = unique_named_nets(nlB, topB.name)
            common_names = sorted(namedA.keys() & namedB.keys())
            for name in common_names:
                cmp_.same_nets(namedA[name], namedB[name], True)
            res["t3"]["required_top_net_pairs"] = len(common_names)
            xref = pya.NetlistCrossReference()
            ok = cmp_.compare(nlA, nlB, xref)
            res["t3"]["netlist_comparer_equal"] = bool(ok)
            if not ok: t3f.append("T3 NetlistComparer: netlists NOT equivalent")
            # Still check every named gold net, including internal and duplicate
            # names that could not be constrained before comparison.
            viol = []
            try:
                for cp in xref.each_circuit_pair():
                    for np_ in xref.each_net_pair(cp):
                        a = np_.first(); b = np_.second()
                        na_ = a.name if a else None; nb_ = b.name if b else None
                        if na_ and nb_ and na_ != nb_: viol.append([na_, nb_])
                        elif na_ and not nb_: viol.append([na_, None])
            except Exception as e:
                res["t3"]["xref_error"] = repr(e)[:120]
            viol.sort(key=lambda v: (str(v[0]), str(v[1])))
            res["t3"]["named_net_violations"] = viol[:10]
            if viol: t3f.append("T3 named net(s) map to a different net: %s" % viol[:5])
        if t3_hard: fail.extend(t3f)
        else:
            advisory.extend(t3f); warn.extend(t3f)
        res["t3"]["findings"] = sorted(t3f)

    # ---- verdict ------------------------------------------------------------
    res["advisory_findings"] = sorted(advisory)
    res["advisory_fail"] = bool([a for a in advisory if a.startswith("T3 ")])
    res["skipped_hard_checks"] = sorted(skipped_hard)
    res["warnings"] = sorted(warn)
    if fail:
        res["verdict"] = "FAIL"; res["reason"] = "; ".join(fail)
    elif skipped_hard:
        res["verdict"] = "INDETERMINATE"
        res["reason"] = "hard check(s) not evaluated: " + "; ".join(sorted(skipped_hard))
    elif degenerate:
        res["verdict"] = "NA"
        res["reason"] = ("gold layout has no circuit (0 instances, 0 nets with terminals) - "
                         "circuit equivalence is undefined; tier 0 geometry inventory passed")
    else:
        res["verdict"] = "PASS"; res["reason"] = "equivalent"
    res["timing"]["compare"] = round(time.time() - tB, 2)
    write_out(0)

except SystemExit:
    raise
except BaseException as e:
    import traceback
    res["verdict"] = "ERROR"
    res["reason"] = "%s: %s" % (type(e).__name__, str(e)[:300])
    res["traceback"] = traceback.format_exc()[-1200:]
    write_out(1)
