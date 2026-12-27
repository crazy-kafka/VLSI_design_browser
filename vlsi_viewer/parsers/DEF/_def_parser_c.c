#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <stdio.h>

#if PY_VERSION_HEX < 0x030A0000
static PyObject *py_newref(PyObject *o) { Py_INCREF(o); return o; }
#define Py_NewRef(o) py_newref((PyObject *)(o))
#endif

/* C DEF parser extension (beta) — single translation unit.
 *
 * Kept in one file on purpose: deploy_def_c_ext.py compiles this source directly
 * (setuptools or a direct gcc/clang/zig driver) without a generated build system.
 *
 * Section index (top to bottom):
 *   1. Constants, limits and lexical helpers (whitespace/name/number checks)
 *   2. Tiny buffers and token vectors (Buf, Point, ViaName, Rect, TokVec)
 *   3. Parser context, streaming input reader and progress/cancel hooks (Ctx)
 *   4. Python object construction helpers and net builder (DefNet and friends)
 *   5. Wiring-tail token scanner (points, vias, rectangles, virtual points)
 *   6. Wiring form grammar (regular/special prefixes and boundaries)
 *   7. Statement reader (multi-line statements up to ';' or END marker)
 *   8. Section helpers and handlers (DESIGN, UNITS, DIEAREA, TRACKS, NDR,
 *      COMPONENTS, PINS, BLOCKAGES, SPECIALNETS, NETS)
 *   9. Main parser loop, result assembly and Python entry point (parse_chunks)
 *
 * Parses the common DEF grammar and builds the existing Python data objects.
 * On any construct whose semantics are not reproduced exactly it raises
 * UnsupportedDef; the Python facade then reruns the input with the baseline
 * parser when no data callbacks have emitted.
 */

static PyObject *UnsupportedException = NULL;
static PyObject *Class_DefComponent = NULL;
static PyObject *Class_DefPin = NULL;
static PyObject *Class_DefBlockage = NULL;
static PyObject *Class_DefTrack = NULL;
static PyObject *Class_DefNdrRule = NULL;
static PyObject *Class_DefNdrLayer = NULL;
static PyObject *Class_DefNet = NULL;
static PyObject *Class_DefWire = NULL;
static PyObject *Class_DefSWire = NULL;
static PyObject *Class_DefSPolygon = NULL;
static PyObject *Str_default = NULL;
static PyObject *Str_PATH = NULL;
static PyObject *Str_RECT = NULL;
static PyObject *Str_POLYGON = NULL;

static const char *WIRE_KEYWORDS[] = {
    "COVER", "FIXED", "ROUTED", "NOSHIELD", "SHIELD", "NEW", "POLYGON",
    "RECT", "VIA", "SHAPE", "STYLE", "MASK", "DO", "STEP", "BY", "SOURCE",
    "USE", "VOLTAGE", "WEIGHT", "PATTERN", "PROPERTY", "FIXEDBUMP",
    "ROUTEHALO", "HALO", "REGION", "XTALK", "NONDEFAULTRULE", "SHIELDNET",
    "VPIN", "SUBNET", "ESTCAP", "FREQUENCY", "ORIGINAL", "DIST", "NETLIST",
    "USER", "TIMING", NULL
};
static const char *NON_WIRING[] = {
    "SOURCE", "USE", "VOLTAGE", "FIXEDBUMP", "PATTERN", "WEIGHT", "PROPERTY",
    "XTALK", "NONDEFAULTRULE", "SHIELDNET", "VPIN", "SUBNET", "ESTCAP",
    "FREQUENCY", "ORIGINAL", NULL
};
static const char *ORIENT_CODES[] = {"N", "S", "W", "E", "FN", "FS", "FW", "FE", NULL};
static const char *PSTATUS_LIST[] = {"FIXED", "COVER", "PLACED", "UNPLACED", NULL};
static const char *SOURCE_LIST[] = {"NETLIST", "DIST", "USER", "TIMING", NULL};
static const char *DIRECTION_LIST[] = {"INPUT", "OUTPUT", "INOUT", "FEEDTHRU", NULL};
static const char *USE_LIST[] = {"ANALOG", "CLOCK", "GROUND", "POWER", "RESET", "SCAN", "SIGNAL", "TIEOFF", NULL};

static int is_ws(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v';
}
static int is_digit(unsigned char c) { return c >= '0' && c <= '9'; }
static int is_alpha(unsigned char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
static int is_name_char(unsigned char c) {
    return is_alpha(c) || is_digit(c) || c == '_' || c == '/' || c == '[' || c == ']';
}
static int is_word_char(unsigned char c) {
    return is_alpha(c) || is_digit(c) || c == '_';
}
static int in_list(const char *s, size_t n, const char **items) {
    for (int i = 0; items[i]; i++) {
        size_t l = strlen(items[i]);
        if (l == n && memcmp(items[i], s, n) == 0) return 1;
    }
    return 0;
}
static int starts_with(const char *s, size_t n, const char *lit) {
    size_t l = strlen(lit);
    return n >= l && memcmp(s, lit, l) == 0;
}
static int contains(const char *s, size_t n, const char *lit) {
    size_t l = strlen(lit);
    if (l == 0) return 1;
    if (n < l) return 0;
    const char *p = s;
    size_t rem = n;
    while (rem >= l) {
        const char *q = (const char *)memchr(p, lit[0], rem - l + 1);
        if (!q) return 0;
        if (memcmp(q, lit, l) == 0) return 1;
        size_t adv = (size_t)(q - p) + 1;
        p += adv;
        rem -= adv;
    }
    return 0;
}
static int contains_end_design(const char *s, size_t n) {
    /* re_end_design = re.compile(r'END\s+DESIGN') */
    for (size_t i = 0; i + 3 <= n; i++) {
        if (memcmp(s + i, "END", 3) == 0) {
            size_t j = i + 3;
            while (j < n && is_ws((unsigned char)s[j])) j++;
            if (j > i + 3 && j + 6 <= n && memcmp(s + j, "DESIGN", 6) == 0) return 1;
        }
    }
    return 0;
}
static int line_contains_end(const char *s, size_t n) {
    /* line.lstrip().startswith('END ') */
    size_t i = 0;
    while (i < n && is_ws((unsigned char)s[i])) i++;
    return n - i >= 4 && memcmp(s + i, "END ", 4) == 0;
}
static int parse_int_slice(const char *s, size_t n, int64_t *out) {
    if (n == 0) return 0;
    size_t i = 0;
    int neg = 0;
    if (s[0] == '-') { neg = 1; i = 1; }
    if (i >= n) return 0;
    uint64_t limit = neg ? 9223372036854775808ULL : 9223372036854775807ULL;
    uint64_t v = 0;
    for (; i < n; i++) {
        if (!is_digit((unsigned char)s[i])) return 0;
        uint64_t d = (uint64_t)(s[i] - '0');
        if (v > (limit - d) / 10U) return 0;
        v = v * 10U + d;
    }
    if (neg) {
        if (v == 9223372036854775808ULL) *out = INT64_MIN;
        else *out = -(int64_t)v;
    } else {
        *out = (int64_t)v;
    }
    return 1;
}
static int parse_uint_slice(const char *s, size_t n, int64_t *out) {
    if (n == 0) return 0;
    uint64_t v = 0;
    const uint64_t limit = 9223372036854775807ULL;
    for (size_t i = 0; i < n; i++) {
        if (!is_digit((unsigned char)s[i])) return 0;
        uint64_t d = (uint64_t)(s[i] - '0');
        if (v > (limit - d) / 10U) return 0;
        v = v * 10U + d;
    }
    *out = (int64_t)v;
    return 1;
}

typedef struct { const char *p; size_t n; } Line;

typedef struct {
    char *data;
    size_t len, cap;
} Buf;

static int buf_reserve(Buf *b, size_t extra) {
    if (extra > SIZE_MAX - b->len - 1) return -1;
    size_t need = b->len + extra + 1;
    if (need <= b->cap) return 0;
    size_t cap = b->cap ? b->cap : 256;
    while (cap < need) {
        if (cap > SIZE_MAX / 2) { cap = need; break; }
        cap *= 2;
    }
    char *p = (char *)realloc(b->data, cap);
    if (!p) return -1;
    b->data = p;
    b->cap = cap;
    return 0;
}
static int buf_append(Buf *b, const char *s, size_t n) {
    if (buf_reserve(b, n) < 0) return -1;
    memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
    return 0;
}
static int buf_append_char(Buf *b, char c) {
    if (buf_reserve(b, 1) < 0) return -1;
    b->data[b->len++] = c;
    b->data[b->len] = '\0';
    return 0;
}
static void buf_free(Buf *b) { free(b->data); b->data = NULL; b->len = b->cap = 0; }

/* ---------------- 2. tiny vectors ---------------- */
typedef struct {
    int is_vpt;
    int64_t x, y;
    int has_ext;
    int64_t ext;
} Point;

typedef struct {
    const char *name;
    size_t name_len;
    const char *orient;
    size_t orient_len;
    int has_orient;
} ViaName;

typedef struct {
    size_t point_idx;
    ViaName name;
} ViaSlot;

typedef struct {
    int64_t x0, y0, x1, y1;
} Rect;

typedef struct {
    Point *v;
    size_t len, cap;
    ViaSlot *vias;
    size_t vias_len, vias_cap;
    Rect *rects;
    size_t rects_len, rects_cap;
} TokVec;

static void tokvec_init(TokVec *tv) { memset(tv, 0, sizeof(*tv)); }
static void tokvec_free(TokVec *tv) {
    free(tv->v); free(tv->vias); free(tv->rects); memset(tv, 0, sizeof(*tv));
}
static int tokvec_point(TokVec *tv, Point p) {
    if (tv->len == tv->cap) {
        size_t cap = tv->cap ? tv->cap * 2 : 16;
        Point *v = (Point *)realloc(tv->v, cap * sizeof(Point));
        if (!v) return -1;
        tv->v = v; tv->cap = cap;
    }
    tv->v[tv->len++] = p;
    return 0;
}
static int tokvec_via(TokVec *tv, size_t idx, ViaName name) {
    if (tv->vias_len == tv->vias_cap) {
        size_t cap = tv->vias_cap ? tv->vias_cap * 2 : 8;
        ViaSlot *v = (ViaSlot *)realloc(tv->vias, cap * sizeof(ViaSlot));
        if (!v) return -1;
        tv->vias = v; tv->vias_cap = cap;
    }
    tv->vias[tv->vias_len].point_idx = idx;
    tv->vias[tv->vias_len].name = name;
    tv->vias_len++;
    return 0;
}
static int tokvec_rect(TokVec *tv, Rect r) {
    if (tv->rects_len == tv->rects_cap) {
        size_t cap = tv->rects_cap ? tv->rects_cap * 2 : 8;
        Rect *v = (Rect *)realloc(tv->rects, cap * sizeof(Rect));
        if (!v) return -1;
        tv->rects = v; tv->rects_cap = cap;
    }
    tv->rects[tv->rects_len++] = r;
    return 0;
}

/* ---------------- 3. parser context and streaming input ---------------- */
typedef struct {
    PyObject *chunk_iter;    /* Python iterator yielding bounded str chunks */
    PyObject *line_seq;      /* concrete list/tuple of lines in lines= mode */
    Py_ssize_t line_pos, line_total;
    int lines_mode;
    Buf inbuf;               /* unconsumed input bytes */
    size_t in_pos;           /* consumed prefix of inbuf */
    Buf linebuf;             /* reusable storage for the current Line */
    int input_eof;
    long long line_count;
    long long n_forms, n_points, statement_lines_max, statement_chars_max, points_max;
    long long n_virtual, n_rects;
    long long n_nets, n_special_nets;
    long long declared_nets, declared_special_nets; /* -1 => None */
    long long db_unit;
    long long width, height;
    PyObject *design_name;
    PyObject *components;
    PyObject *nets;
    PyObject *pins;
    PyObject *ndrs;
    PyObject *blockages;
    PyObject *tracks;
    PyObject *die_area;
    PyObject *shape;
    PyObject *layers_used;
    int skip_comp, parse_pin, parse_blockage, parse_net, parse_specialnet, parse_ndr;
    int ignore_phy, ignore_filler;
    int have_design;
    PyObject *component_sink;
    PyObject *net_sink;
    PyObject *puts;
    PyObject *cancel;
    PyObject *heartbeat_cb;
    double heartbeat_seconds;
    double reported_at;
    int section_id; /* 0 none, 1 NETS, 2 SPECIALNETS */
    long long n_non_orthogonal;
    int ended_at_last_type;
    int failed;
    TokVec tok;
} Ctx;

static int unsup(Ctx *c, const char *msg) {
    if (c) c->failed = 1;
    PyErr_Format(UnsupportedException, "%s", msg ? msg : "unsupported DEF syntax");
    return -1;
}
static int pymem(Ctx *c) {
    if (c) c->failed = 1;
    if (!PyErr_Occurred()) PyErr_NoMemory();
    return -1;
}

static double now_seconds(void) { return (double)time(NULL); }

static int heartbeat_fire(Ctx *c) {
    if (c->heartbeat_cb == Py_None) return 0;
    PyObject *ln = PyLong_FromLongLong(c->line_count);
    PyObject *sec = PyLong_FromLong(c->section_id);
    PyObject *nn = PyLong_FromLongLong(c->n_nets);
    PyObject *dn = c->declared_nets >= 0 ? PyLong_FromLongLong(c->declared_nets) : Py_NewRef(Py_None);
    PyObject *ns = PyLong_FromLongLong(c->n_special_nets);
    PyObject *ds = c->declared_special_nets >= 0 ? PyLong_FromLongLong(c->declared_special_nets) : Py_NewRef(Py_None);
    PyObject *res = PyObject_CallFunctionObjArgs(c->heartbeat_cb, ln, sec, nn, dn, ns, ds, NULL);
    Py_XDECREF(ln); Py_XDECREF(sec); Py_XDECREF(nn); Py_XDECREF(dn); Py_XDECREF(ns); Py_XDECREF(ds);
    if (!res) { c->failed = 1; return -1; }
    Py_DECREF(res);
    return 0;
}

static int fetch_chunk(Ctx *c) {
    if (c->input_eof || !c->chunk_iter) {
        c->input_eof = 1;
        return 0;
    }
    for (;;) {
        PyObject *chunk = PyIter_Next(c->chunk_iter);
        if (!chunk) {
            if (PyErr_Occurred()) {
                c->failed = 1;
                return -1;
            }
            c->input_eof = 1;
            return 0;
        }
        if (!PyUnicode_Check(chunk)) {
            Py_DECREF(chunk);
            c->failed = 1;
            PyErr_SetString(PyExc_TypeError, "DEF input chunks must be str");
            return -1;
        }
        if (!PyUnicode_IS_ASCII(chunk)) {
            Py_DECREF(chunk);
            return unsup(c, "non-ascii DEF");
        }
        Py_ssize_t n = 0;
        const char *s = PyUnicode_AsUTF8AndSize(chunk, &n);
        if (!s) {
            Py_DECREF(chunk);
            c->failed = 1;
            return -1;
        }
        if (n > 0) {
            if (buf_append(&c->inbuf, s, (size_t)n) < 0) {
                Py_DECREF(chunk);
                return pymem(c);
            }
        }
        Py_DECREF(chunk);
        if (n > 0) return 0;
    }
}

static int line_from_range(Ctx *c, size_t start, size_t end, Line *out) {
    size_t n = end - start;
    c->linebuf.len = 0;
    if (n > 0 && buf_append(&c->linebuf, c->inbuf.data + start, n) < 0)
        return pymem(c);
    c->in_pos = end;
    if (c->in_pos >= c->inbuf.len) {
        c->in_pos = 0;
        c->inbuf.len = 0;
    } else if (c->in_pos >= (1u << 20)) {
        size_t remain = c->inbuf.len - c->in_pos;
        memmove(c->inbuf.data, c->inbuf.data + c->in_pos, remain);
        c->inbuf.len = remain;
        c->in_pos = 0;
        c->inbuf.data[remain] = '\0';
    }
    out->p = n > 0 ? c->linebuf.data : NULL;
    out->n = n;
    return 0;
}

static int read_line(Ctx *c, Line *out) {
    c->line_count++;
    if (c->heartbeat_seconds <= 0.0 || (c->line_count & 4095) == 0) {
        double now = now_seconds();
        if (!(now - c->reported_at < c->heartbeat_seconds)) {
            c->reported_at = now;
            if (heartbeat_fire(c) < 0) return -1;
        }
    }
    if (c->lines_mode) {
        Py_ssize_t total = c->line_total;
        if (PyList_Check(c->line_seq)) {
            total = PyList_GET_SIZE(c->line_seq);
            if (total != c->line_total)
                return unsup(c, "lines list mutated during parse");
        }
        if (c->line_pos >= total) {
            out->p = NULL;
            out->n = 0;
            return 0;
        }
        PyObject *item = PyList_Check(c->line_seq)
            ? PyList_GET_ITEM(c->line_seq, c->line_pos)
            : PyTuple_GET_ITEM(c->line_seq, c->line_pos);
        c->line_pos++;
        if (!PyUnicode_Check(item)) {
            if (PyList_Check(c->line_seq))
                PyErr_SetString(PyExc_TypeError, "DEF lines must contain str");
            else
                PyErr_SetString(PyExc_TypeError, "DEF lines must contain str");
            c->failed = 1;
            return -1;
        }
        if (!PyUnicode_IS_ASCII(item)) return unsup(c, "non-ascii DEF");
        Py_ssize_t n = 0;
        const char *bytes = PyUnicode_AsUTF8AndSize(item, &n);
        if (!bytes) { c->failed = 1; return -1; }
        c->linebuf.len = 0;
        if (n > 0 && buf_append(&c->linebuf, bytes, (size_t)n) < 0)
            return pymem(c);
        if (n == 0) {
            out->p = NULL;
            out->n = 0;
            return 0;
        }
        out->p = c->linebuf.data;
        out->n = (size_t)n;
        return 0;
    }
    for (;;) {
        if (c->in_pos < c->inbuf.len) {
            const char *base = c->inbuf.data + c->in_pos;
            size_t avail = c->inbuf.len - c->in_pos;
            const char *nl = (const char *)memchr(base, '\n', avail);
            if (nl) {
                size_t end = (size_t)(nl - c->inbuf.data) + 1;
                return line_from_range(c, c->in_pos, end, out);
            }
        }
        int had = c->in_pos < c->inbuf.len;
        if (fetch_chunk(c) < 0) return -1;
        if (c->input_eof) {
            if (had && c->in_pos < c->inbuf.len) {
                return line_from_range(c, c->in_pos, c->inbuf.len, out);
            }
            out->p = NULL;
            out->n = 0;
            return 0;
        }
    }
}

/* ---------------- 4. Python object construction helpers ---------------- */
static PyObject *mk_str(const char *p, size_t n) {
    return PyUnicode_FromStringAndSize(p, (Py_ssize_t)n);
}
static PyObject *mk_int(long long v) { return PyLong_FromLongLong(v); }

static PyObject *make_component(const char *comp, size_t clen,
                                const char *model, size_t mlen,
                                const char *source, size_t slen, int has_source,
                                const char *pstatus, size_t plen,
                                int64_t x, int64_t y,
                                const char *orient, size_t olen) {
    PyObject *a = mk_str(comp, clen), *b = mk_str(model, mlen);
    PyObject *s = has_source ? mk_str(source, slen) : Py_NewRef(Py_None);
    PyObject *p = mk_str(pstatus, plen), *xo = mk_int(x), *yo = mk_int(y);
    PyObject *o = mk_str(orient, olen);
    if (!a || !b || !s || !p || !xo || !yo || !o) { goto fail; }
    PyObject *res = PyObject_CallFunctionObjArgs(
        Class_DefComponent, a, b, s, p, xo, yo, o, NULL);
    Py_DECREF(a); Py_DECREF(b); Py_DECREF(s); Py_DECREF(p);
    Py_DECREF(xo); Py_DECREF(yo); Py_DECREF(o);
    return res;
fail:
    Py_XDECREF(a); Py_XDECREF(b); Py_XDECREF(s); Py_XDECREF(p);
    Py_XDECREF(xo); Py_XDECREF(yo); Py_XDECREF(o);
    return NULL;
}

static PyObject *make_pin(const char *pin, size_t plen,
                          const char *direction, size_t dlen,
                          const char *layer, size_t llen,
                          const char *pstatus, size_t stlen,
                          int64_t x, int64_t y,
                          const char *orient, size_t olen) {
    PyObject *a = mk_str(pin, plen), *b = mk_str(direction, dlen);
    PyObject *l = mk_str(layer, llen), *s = mk_str(pstatus, stlen);
    PyObject *xo = mk_int(x), *yo = mk_int(y), *o = mk_str(orient, olen);
    if (!a || !b || !l || !s || !xo || !yo || !o) {
        Py_XDECREF(a); Py_XDECREF(b); Py_XDECREF(l); Py_XDECREF(s);
        Py_XDECREF(xo); Py_XDECREF(yo); Py_XDECREF(o);
        return NULL;
    }
    PyObject *res = PyObject_CallFunctionObjArgs(
        Class_DefPin, a, b, l, s, xo, yo, o, NULL);
    Py_DECREF(a); Py_DECREF(b); Py_DECREF(l); Py_DECREF(s);
    Py_DECREF(xo); Py_DECREF(yo); Py_DECREF(o);
    return res;
}

static PyObject *mk_pair(int64_t x, int64_t y) {
    PyObject *xo = mk_int(x), *yo = mk_int(y);
    if (!xo || !yo) { Py_XDECREF(xo); Py_XDECREF(yo); return NULL; }
    PyObject *t = PyTuple_New(2);
    if (!t) { Py_DECREF(xo); Py_DECREF(yo); return NULL; }
    PyTuple_SET_ITEM(t, 0, xo);
    PyTuple_SET_ITEM(t, 1, yo);
    return t;
}

static PyObject *make_wire(PyObject *layer, PyObject *rule,
                           int64_t x0, int64_t y0, int64_t x1, int64_t y1,
                           const ViaName *via) {
    PyObject *p0 = mk_pair(x0, y0), *p1 = mk_pair(x1, y1);
    if (!p0 || !p1) { Py_XDECREF(p0); Py_XDECREF(p1); return NULL; }
    PyObject *vname = (via && via->name) ? mk_str(via->name, via->name_len)
                                         : Py_NewRef(Py_None);
    PyObject *vori = (via && via->has_orient) ? mk_str(via->orient, via->orient_len)
                                              : Py_NewRef(Py_None);
    if (!vname || !vori) {
        Py_DECREF(p0); Py_DECREF(p1);
        Py_XDECREF(vname); Py_XDECREF(vori);
        return NULL;
    }
    PyObject *res = PyObject_CallFunctionObjArgs(
        Class_DefWire, layer, rule, p0, p1, vname, vori, NULL);
    Py_DECREF(p0); Py_DECREF(p1);
    Py_DECREF(vname); Py_DECREF(vori);
    return res;
}

static PyObject *make_swire(PyObject *layer, PyObject *width_obj,
                            int64_t x0, int64_t y0, int64_t e0,
                            int64_t x1, int64_t y1, int64_t e1,
                            const ViaName *via, PyObject *shape_obj) {
    PyObject *vname = (via && via->name) ? mk_str(via->name, via->name_len)
                                         : Py_NewRef(Py_None);
    PyObject *vori = (via && via->has_orient) ? mk_str(via->orient, via->orient_len)
                                              : Py_NewRef(Py_None);
    if (!vname || !vori) {
        Py_XDECREF(vname); Py_XDECREF(vori);
        return NULL;
    }
    PyObject *n0 = mk_int(x0), *n1 = mk_int(y0), *n2 = mk_int(e0);
    PyObject *n3 = mk_int(x1), *n4 = mk_int(y1), *n5 = mk_int(e1);
    PyObject *res = NULL;
    if (n0 && n1 && n2 && n3 && n4 && n5) {
        res = PyObject_CallFunctionObjArgs(
            Class_DefSWire, layer, width_obj, n0, n1, n2, n3, n4, n5,
            vname, vori, shape_obj, NULL);
    }
    Py_DECREF(vname); Py_DECREF(vori);
    Py_XDECREF(n0); Py_XDECREF(n1); Py_XDECREF(n2);
    Py_XDECREF(n3); Py_XDECREF(n4); Py_XDECREF(n5);
    return res;
}

/* Forward declaration for net builder */
typedef struct {
    Ctx *c;
    PyObject *net;
    PyObject *connect_pins;
    PyObject *wiring;
    PyObject *swiring;
    PyObject *polygons;
    PyObject *rects;
    PyObject *via_by_layer;
    PyObject *use;       /* borrowed/owned? owned new ref or NULL */
    int has_use;
    int is_special;
    long long via_points;
    long long virtual_points;
    int reused;
    const char *net_name;
    size_t net_name_len;
    TokVec tv;
} NetBuild;

/* ---------------- 5. token scanner on a wiring tail ---------------- */

typedef struct {
    const char *s;
    size_t len;
    size_t p;
} Scan;

static void sc_skip_ws(Scan *sc) {
    while (sc->p < sc->len && is_ws((unsigned char)sc->s[sc->p])) sc->p++;
}
static int sc_skip_ws_req(Scan *sc) {
    size_t start = sc->p;
    sc_skip_ws(sc);
    return sc->p > start;
}
static int sc_num(Scan *sc, int *is_star, int64_t *val) {
    if (sc->p < sc->len && sc->s[sc->p] == '*') {
        sc->p++; *is_star = 1; *val = 0; return 1;
    }
    size_t start = sc->p;
    if (sc->p < sc->len && sc->s[sc->p] == '-') sc->p++;
    size_t digits = sc->p;
    while (sc->p < sc->len && is_digit((unsigned char)sc->s[sc->p])) sc->p++;
    if (sc->p == digits) return 0;
    if (sc->p - start > 19 || !parse_int_slice(sc->s + start, sc->p - start, val)) return 0;
    *is_star = 0;
    return 1;
}
static int sc_signed_int(Scan *sc, int64_t *val) {
    size_t start = sc->p;
    if (sc->p < sc->len && sc->s[sc->p] == '-') sc->p++;
    size_t digits = sc->p;
    while (sc->p < sc->len && is_digit((unsigned char)sc->s[sc->p])) sc->p++;
    if (sc->p == digits) return 0;
    if (sc->p - start > 19 || !parse_int_slice(sc->s + start, sc->p - start, val)) return 0;
    return 1;
}
static int try_virtual(Scan *sc, int *sx, int64_t *vx, int *sy, int64_t *vy) {
    size_t save = sc->p;
    if (sc->p + 7 > sc->len || memcmp(sc->s + sc->p, "VIRTUAL", 7) != 0) { sc->p = save; return 0; }
    sc->p += 7;
    sc_skip_ws(sc);
    if (sc->p >= sc->len || sc->s[sc->p] != '(') { sc->p = save; return 0; }
    sc->p++;
    sc_skip_ws(sc);
    if (!sc_num(sc, sx, vx)) { sc->p = save; return 0; }
    if (!sc_skip_ws_req(sc)) { sc->p = save; return 0; }
    if (!sc_num(sc, sy, vy)) { sc->p = save; return 0; }
    sc_skip_ws(sc);
    if (sc->p >= sc->len || sc->s[sc->p] != ')') { sc->p = save; return 0; }
    sc->p++;
    return 1;
}
static int try_rect(Scan *sc, int64_t vals[4]) {
    size_t save = sc->p;
    if (sc->p + 4 > sc->len || memcmp(sc->s + sc->p, "RECT", 4) != 0) { sc->p = save; return 0; }
    sc->p += 4;
    sc_skip_ws(sc);
    if (sc->p >= sc->len || sc->s[sc->p] != '(') { sc->p = save; return 0; }
    sc->p++;
    sc_skip_ws(sc);
    for (int i = 0; i < 4; i++) {
        if (i > 0 && !sc_skip_ws_req(sc)) { sc->p = save; return 0; }
        if (!sc_signed_int(sc, &vals[i])) { sc->p = save; return 0; }
    }
    sc_skip_ws(sc);
    if (sc->p >= sc->len || sc->s[sc->p] != ')') { sc->p = save; return 0; }
    sc->p++;
    return 1;
}
static int try_point(Scan *sc, int *sx, int64_t *x, int *sy, int64_t *y,
                     int *has_ext, int64_t *ext) {
    size_t save = sc->p;
    if (sc->p >= sc->len || sc->s[sc->p] != '(') return 0;
    sc->p++;
    sc_skip_ws(sc);
    if (!sc_num(sc, sx, x)) { sc->p = save; return 0; }
    if (!sc_skip_ws_req(sc)) { sc->p = save; return 0; }
    if (!sc_num(sc, sy, y)) { sc->p = save; return 0; }
    size_t after_y = sc->p;
    int ok = 0;
    if (sc_skip_ws_req(sc)) {
        if (sc_signed_int(sc, ext)) {
            sc_skip_ws(sc);
            if (sc->p < sc->len && sc->s[sc->p] == ')') { sc->p++; *has_ext = 1; ok = 1; }
            else sc->p = after_y;
        } else sc->p = after_y;
    } else sc->p = after_y;
    if (!ok) {
        sc->p = after_y;
        sc_skip_ws(sc);
        if (sc->p < sc->len && sc->s[sc->p] == ')') { sc->p++; *has_ext = 0; ok = 1; }
    }
    if (!ok) sc->p = save;
    return ok;
}
static int try_via(Scan *sc, ViaName *out) {
    size_t save = sc->p;
    size_t start = sc->p;
    while (sc->p < sc->len && is_name_char((unsigned char)sc->s[sc->p])) sc->p++;
    if (sc->p == start) { sc->p = save; return 0; }
    out->name = sc->s + start;
    out->name_len = sc->p - start;
    out->orient = NULL; out->orient_len = 0; out->has_orient = 0;
    size_t after_name = sc->p;
    if (sc_skip_ws_req(sc)) {
        size_t ostart = sc->p;
        int matched = 0;
        for (int i = 0; ORIENT_CODES[i]; i++) {
            size_t ol = strlen(ORIENT_CODES[i]);
            if (ostart + ol <= sc->len && memcmp(sc->s + ostart, ORIENT_CODES[i], ol) == 0) {
                out->orient = sc->s + ostart;
                out->orient_len = ol;
                out->has_orient = 1;
                sc->p = ostart + ol;
                matched = 1;
                break;
            }
        }
        if (!matched) sc->p = after_name;
    } else sc->p = after_name;
    return 1;
}

typedef struct {
    int have_x, have_y;
    int64_t x, y;
} LastCoord;

static int vias_setdefault(TokVec *tv, size_t idx, ViaName name) {
    if (tv->vias_len > 0 && tv->vias[tv->vias_len - 1].point_idx == idx) return 0;
    return tokvec_via(tv, idx, name);
}

static int scan_tail(Ctx *c, const char *tail, size_t tlen, LastCoord *last, TokVec *tv) {
    /* Reject non-ASCII / huge numbers / impossible cases for the strict C path. */
    size_t digit_run = 0;
    int glued = 0;
    size_t extra = 0;
    for (size_t i = 0; i < tlen; i++) {
        unsigned char ch = (unsigned char)tail[i];
        if (ch >= 128) return unsup(c, "non-ascii tail");
        if (is_digit(ch)) { if (++digit_run > 18) return unsup(c, "huge digit run"); }
        else digit_run = 0;
        if (i > 0) {
            unsigned char a = (unsigned char)tail[i - 1], b = ch;
            if ((is_digit(a) && b == '*') || (a == '*' && is_digit(b))) {
                glued = 1;
                extra++;
            }
        }
    }
    char *owned = NULL;
    const char *s = tail;
    size_t n = tlen;
    if (glued) {
        owned = (char *)malloc(tlen + extra + 1);
        if (!owned) return pymem(c);
        size_t oi = 0;
        for (size_t i = 0; i < tlen; i++) {
            if (i > 0) {
                unsigned char a = (unsigned char)tail[i - 1], b = (unsigned char)tail[i];
                if ((is_digit(a) && b == '*') || (a == '*' && is_digit(b))) owned[oi++] = ' ';
            }
            owned[oi++] = tail[i];
        }
        s = owned; n = oi;
    }
    tv->len = 0; tv->vias_len = 0; tv->rects_len = 0;
    int have_leading = 0;
    ViaName leading = {0};
    Scan sc = {s, n, 0};
    while (sc.p < sc.len) {
        int sx = 0, sy = 0;
        int64_t vx = 0, vy = 0;
        if (try_virtual(&sc, &sx, &vx, &sy, &vy)) {
            if ((sx && !last->have_x) || (sy && !last->have_y)) {
                free(owned); c->failed = 1;
                PyErr_SetString(PyExc_ValueError,
                    "'*' used as the first routing coordinate, which the DEF reference forbids ('First coordinate cannot use *')");
                return -1;
            }
            if (sx) vx = last->x;
            if (sy) vy = last->y;
            last->x = vx; last->y = vy; last->have_x = last->have_y = 1;
            Point pt = {1, vx, vy, 0, 0};
            if (tokvec_point(tv, pt) < 0) { free(owned); return pymem(c); }
            if (have_leading) {
                if (vias_setdefault(tv, tv->len - 1, leading) < 0) {
                    free(owned); return pymem(c);
                }
                have_leading = 0;
            }
            continue;
        }
        int64_t rv[4];
        if (try_rect(&sc, rv)) {
            if (!last->have_x || !last->have_y) {
                free(owned); c->failed = 1;
                PyErr_SetString(PyExc_ValueError,
                    "a RECT placed before any routing point, so there is nothing for its deltas to be relative to");
                return -1;
            }
            Rect r = {last->x + rv[0], last->y + rv[1], last->x + rv[2], last->y + rv[3]};
            if (tokvec_rect(tv, r) < 0) { free(owned); return pymem(c); }
            continue;
        }
        int has_ext = 0;
        int64_t ext = 0;
        if (try_point(&sc, &sx, &vx, &sy, &vy, &has_ext, &ext)) {
            if ((sx && !last->have_x) || (sy && !last->have_y)) {
                free(owned); c->failed = 1;
                PyErr_SetString(PyExc_ValueError,
                    "'*' used as the first routing coordinate, which the DEF reference forbids ('First coordinate cannot use *')");
                return -1;
            }
            if (sx) vx = last->x;
            if (sy) vy = last->y;
            last->x = vx; last->y = vy; last->have_x = last->have_y = 1;
            Point pt = {0, vx, vy, has_ext, ext};
            if (tokvec_point(tv, pt) < 0) { free(owned); return pymem(c); }
            if (have_leading) {
                if (vias_setdefault(tv, tv->len - 1, leading) < 0) {
                    free(owned); return pymem(c);
                }
                have_leading = 0;
            }
            continue;
        }
        ViaName vn;
        if (try_via(&sc, &vn)) {
            if (in_list(vn.name, vn.name_len, WIRE_KEYWORDS)) continue;
            if (tv->len == 0) {
                leading = vn; have_leading = 1;
            } else {
                if (vias_setdefault(tv, tv->len - 1, vn) < 0) {
                    free(owned); return pymem(c);
                }
            }
            continue;
        }
        sc.p++;
    }
    free(owned);
    return 0;
}

static const ViaName *via_get(const TokVec *tv, size_t idx) {
    for (size_t i = 0; i < tv->vias_len; i++) {
        if (tv->vias[i].point_idx == idx) return &tv->vias[i].name;
        if (tv->vias[i].point_idx > idx) break;
    }
    return NULL;
}
static const ViaName *via_get_next(const TokVec *tv, size_t idx, size_t *cursor) {
    size_t i = *cursor;
    while (i < tv->vias_len && tv->vias[i].point_idx < idx) i++;
    if (i < tv->vias_len && tv->vias[i].point_idx == idx) {
        *cursor = i;
        return &tv->vias[i].name;
    }
    *cursor = i;
    return NULL;
}

/* ---------------- 6. form parsing ---------------- */

typedef struct {
    int kind; /* 0 regular, 1 special */
    const char *layer;
    size_t layer_len;
    int has_layer;
    const char *width;
    size_t width_len;
    int has_width;
    const char *rect_layer;
    size_t rect_layer_len;
    int has_rect_layer;
    const char *poly_layer;
    size_t poly_layer_len;
    int has_poly_layer;
    const char *via_name;
    size_t via_name_len;
    int has_via;
    ViaName via_orient;
    const char *taper_rule;
    size_t taper_len;
    int has_taper;
    size_t end; /* prefix end */
} FormInfo;

static int is_form_boundary(const char *s, size_t n, size_t i) {
    if (i >= n) return 0;
    unsigned char cur = (unsigned char)s[i];
    if (!(cur == '+' || is_alpha(cur) || cur == '_')) return 0;
    if (i > 0) {
        unsigned char prev = (unsigned char)s[i - 1];
        if (is_alpha(prev) || is_digit(prev) || prev == '_') return 0;
    }
    return 1;
}

static int parse_wire_layer(const char *s, size_t n, size_t *p, const char **out, size_t *out_len) {
    size_t i = *p;
    if (i >= n) return 0;
    unsigned char ch = (unsigned char)s[i];
    if (!(is_alpha(ch) || ch == '_')) return 0;
    size_t start = i++;
    while (i < n) {
        unsigned char d = (unsigned char)s[i];
        if (is_alpha(d) || is_digit(d) || d == '_' || d == '[' || d == ']' || d == '/' || d == '.') i++;
        else break;
    }
    *out = s + start; *out_len = i - start; *p = i;
    return 1;
}

static int keyword_after_plus(const char *s, size_t n, size_t i, size_t *p_after, const char *kw) {
    size_t p = i;
    if (p >= n || s[p] != '+') return 0;
    p++;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t l = strlen(kw);
    if (p + l > n || memcmp(s + p, kw, l) != 0) return 0;
    p += l;
    *p_after = p;
    return 1;
}

static int match_regular_prefix(const char *s, size_t n, size_t i, FormInfo *fi) {
    size_t p = i;
    memset(fi, 0, sizeof(*fi));
    fi->kind = 0;
    int matched_prefix = 0;
    if (p < n && s[p] == '+') {
        size_t ap;
        const char *kws[] = {"COVER", "FIXED", "ROUTED", "NOSHIELD", NULL};
        for (int k = 0; kws[k]; k++) {
            if (keyword_after_plus(s, n, p, &ap, kws[k]) && ap < n && is_ws((unsigned char)s[ap])) {
                p = ap; matched_prefix = 1; break;
            }
        }
        if (!matched_prefix) return 0;
    } else if (p + 3 <= n && memcmp(s + p, "NEW", 3) == 0) {
        size_t q = p + 3;
        if (q < n && is_ws((unsigned char)s[q])) { p = q; matched_prefix = 1; }
        else return 0;
    } else return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!parse_wire_layer(s, n, &p, &fi->layer, &fi->layer_len)) return 0;
    fi->has_layer = 1;
    /* optional taper clause */
    size_t after_layer = p;
    size_t q = p;
    if (q < n && is_ws((unsigned char)s[q])) {
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (q + 9 <= n && memcmp(s + q, "TAPERRULE", 9) == 0 && q + 9 < n && is_ws((unsigned char)s[q + 9])) {
            q += 9;
            while (q < n && is_ws((unsigned char)s[q])) q++;
            size_t ns = q;
            while (q < n && is_name_char((unsigned char)s[q])) q++;
            if (q == ns) { p = after_layer; }
            else { fi->taper_rule = s + ns; fi->taper_len = q - ns; fi->has_taper = 1; p = q; }
        } else if (q + 5 <= n && memcmp(s + q, "TAPER", 5) == 0 &&
                   (q + 5 == n || !is_word_char((unsigned char)s[q + 5]))) {
            p = q + 5;
        } else {
            p = after_layer;
        }
    }
    /* STYLE directly after layer/taper */
    if (p < n && s[p] == '+') {
        size_t st = p + 1;
        while (st < n && is_ws((unsigned char)s[st])) st++;
        if (st + 5 <= n && memcmp(s + st, "STYLE", 5) == 0 && st + 5 < n && is_ws((unsigned char)s[st + 5])) {
            size_t v = st + 5;
            while (v < n && is_ws((unsigned char)s[v])) v++;
            size_t ds = v;
            while (v < n && is_digit((unsigned char)s[v])) v++;
            if (v > ds) {
                while (v < n && is_ws((unsigned char)s[v])) v++;
                p = v;
            }
        }
    }
    fi->end = p;
    return 1;
}

static int match_shape_mask(const char *s, size_t n, size_t *p) {
    size_t q = *p;
    for (;;) {
        if (q >= n || s[q] != '+') break;
        size_t ap;
        if (keyword_after_plus(s, n, q, &ap, "SHAPE") && ap < n && is_ws((unsigned char)s[ap])) {
            size_t r = ap;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            size_t tok = r;
            while (r < n && !is_ws((unsigned char)s[r])) r++;
            if (r == tok) break;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            q = r; continue;
        }
        if (keyword_after_plus(s, n, q, &ap, "MASK") && ap < n && is_ws((unsigned char)s[ap])) {
            size_t r = ap;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            size_t ds = r;
            while (r < n && is_digit((unsigned char)s[r])) r++;
            if (r == ds) break;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            q = r; continue;
        }
        break;
    }
    *p = q;
    return 0;
}

static int match_special_prefix(const char *s, size_t n, size_t i, FormInfo *fi) {
    size_t p = i;
    memset(fi, 0, sizeof(*fi));
    fi->kind = 1;
    /* Optional {+ COVER|FIXED|ROUTED|SHIELD name | NEW} \s+ */
    size_t save = p;
    int pref = 0;
    if (p < n && s[p] == '+') {
        size_t plus_pos = p;
        size_t q = p + 1;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (q + 6 <= n && memcmp(s + q, "SHIELD", 6) == 0) {
            size_t r = q + 6;
            if (r < n && is_ws((unsigned char)s[r])) {
                while (r < n && is_ws((unsigned char)s[r])) r++;
                size_t ns = r;
                while (r < n && is_name_char((unsigned char)s[r])) r++;
                if (r > ns && r < n && is_ws((unsigned char)s[r])) {
                    while (r < n && is_ws((unsigned char)s[r])) r++;
                    p = r; pref = 1;
                }
            }
        }
        if (!pref) {
            const char *kws[] = {"COVER", "FIXED", "ROUTED", NULL};
            for (int k = 0; kws[k]; k++) {
                size_t ap;
                if (keyword_after_plus(s, n, plus_pos, &ap, kws[k]) && ap < n && is_ws((unsigned char)s[ap])) {
                    size_t r = ap;
                    while (r < n && is_ws((unsigned char)s[r])) r++;
                    p = r; pref = 1; break;
                }
            }
        }
    } else if (p + 3 <= n && memcmp(s + p, "NEW", 3) == 0) {
        size_t q = p + 3;
        if (q < n && is_ws((unsigned char)s[q])) {
            while (q < n && is_ws((unsigned char)s[q])) q++;
            p = q; pref = 1;
        }
    }
    if (!pref) p = save;
    match_shape_mask(s, n, &p);
    /* Branches */
    if (p < n && s[p] == '+') {
        size_t ap;
        if (keyword_after_plus(s, n, p, &ap, "POLYGON")) {
            if (!(ap < n && is_ws((unsigned char)s[ap]))) return 0;
            size_t r = ap;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            if (!parse_wire_layer(s, n, &r, &fi->poly_layer, &fi->poly_layer_len)) return 0;
            fi->has_poly_layer = 1;
            fi->end = r;
            return 1;
        }
        if (keyword_after_plus(s, n, p, &ap, "RECT")) {
            if (!(ap < n && is_ws((unsigned char)s[ap]))) return 0;
            size_t r = ap;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            if (!parse_wire_layer(s, n, &r, &fi->rect_layer, &fi->rect_layer_len)) return 0;
            fi->has_rect_layer = 1;
            fi->end = r;
            return 1;
        }
        if (keyword_after_plus(s, n, p, &ap, "VIA")) {
            if (!(ap < n && is_ws((unsigned char)s[ap]))) return 0;
            size_t r = ap;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            size_t ns = r;
            while (r < n && is_name_char((unsigned char)s[r])) r++;
            if (r == ns) return 0;
            fi->via_name = s + ns; fi->via_name_len = r - ns; fi->has_via = 1;
            size_t after_name = r;
            size_t save2 = r;
            if (r < n && is_ws((unsigned char)s[r])) {
                while (r < n && is_ws((unsigned char)s[r])) r++;
                int matched = 0;
                for (int k = 0; ORIENT_CODES[k]; k++) {
                    size_t ol = strlen(ORIENT_CODES[k]);
                    if (r + ol <= n && memcmp(s + r, ORIENT_CODES[k], ol) == 0) {
                        fi->via_orient.orient = s + r;
                        fi->via_orient.orient_len = ol;
                        fi->via_orient.has_orient = 1;
                        r += ol;
                        matched = 1;
                        break;
                    }
                }
                if (!matched) r = after_name;
            } else r = after_name;
            (void)save2;
            fi->end = r;
            return 1;
        }
    }
    /* LAYER_WITH_WIDTH branch */
    {
        size_t r = p;
        const char *lay; size_t ll;
        size_t save3 = r;
        if (parse_wire_layer(s, n, &r, &lay, &ll)) {
            size_t q = r;
            if (q < n && is_ws((unsigned char)s[q])) {
                while (q < n && is_ws((unsigned char)s[q])) q++;
                if (q < n && is_digit((unsigned char)s[q])) {
                    /* NOT_KEYWORD check: keyword followed by \b */
                    size_t wi = 0;
                    while (wi < ll && is_word_char((unsigned char)lay[wi])) wi++;
                    int bad = 0;
                    for (int k = 0; WIRE_KEYWORDS[k]; k++) {
                        size_t kl = strlen(WIRE_KEYWORDS[k]);
                        if (ll >= kl && memcmp(lay, WIRE_KEYWORDS[k], kl) == 0 &&
                            (ll == kl || !is_word_char((unsigned char)lay[kl]))) { bad = 1; break; }
                    }
                    if (!bad) {
                        size_t ds = q;
                        while (q < n && is_digit((unsigned char)s[q])) q++;
                        fi->layer = lay; fi->layer_len = ll; fi->has_layer = 1;
                        fi->width = s + ds; fi->width_len = q - ds; fi->has_width = 1;
                        while (q < n && is_ws((unsigned char)s[q])) q++;
                        match_shape_mask(s, n, &q);
                        /* STYLE */
                        if (q < n && s[q] == '+') {
                            size_t st = q + 1;
                            while (st < n && is_ws((unsigned char)s[st])) st++;
                            if (st + 5 <= n && memcmp(s + st, "STYLE", 5) == 0 &&
                                st + 5 < n && is_ws((unsigned char)s[st + 5])) {
                                size_t v = st + 5;
                                while (v < n && is_ws((unsigned char)s[v])) v++;
                                size_t d0 = v;
                                while (v < n && is_digit((unsigned char)s[v])) v++;
                                if (v > d0) {
                                    while (v < n && is_ws((unsigned char)s[v])) v++;
                                    q = v;
                                }
                            }
                        }
                        fi->end = q;
                        return 1;
                    }
                }
            }
            (void)save3;
        }
    }
    return 0;
}

static int parse_prefix_at(const char *s, size_t n, size_t i, int kind, FormInfo *fi) {
    if (!is_form_boundary(s, n, i)) return 0;
    if (kind == 0) return match_regular_prefix(s, n, i, fi);
    return match_special_prefix(s, n, i, fi);
}

static int find_next_form(const char *s, size_t n, size_t from, size_t limit, int kind,
                          size_t *pos, FormInfo *fi) {
    if (limit > n) limit = n;
    for (size_t i = from; i < limit; i++) {
        unsigned char ch = (unsigned char)s[i];
        if (!(ch == '+' || is_alpha(ch) || ch == '_')) continue;
        if (parse_prefix_at(s, n, i, kind, fi)) {
            *pos = i;
            return 1;
        }
    }
    return 0;
}

/* Find the first non-wiring clause '+' keyword starting at/after `from`. */
static int find_non_wiring_clause(const char *s, size_t n, size_t from, size_t *pos) {
    for (size_t i = from; i < n; i++) {
        if (s[i] != '+') continue;
        size_t p = i + 1;
        while (p < n && is_ws((unsigned char)s[p])) p++;
        for (int k = 0; NON_WIRING[k]; k++) {
            size_t kl = strlen(NON_WIRING[k]);
            if (p + kl <= n && memcmp(s + p, NON_WIRING[k], kl) == 0 &&
                (p + kl == n || !is_word_char((unsigned char)s[p + kl]))) {
                *pos = i;
                return 1;
            }
        }
    }
    return 0;
}

/* ---------------- 4b. net builder ---------------- */

static int nb_add_rect_obj(NetBuild *nb, PyObject *layer_obj,
                           int64_t x0, int64_t y0, int64_t x1, int64_t y1) {
    PyObject *t = PyTuple_New(5);
    PyObject *v0 = layer_obj ? Py_NewRef(layer_obj) : Py_NewRef(Py_None);
    PyObject *v1 = mk_int(x0), *v2 = mk_int(y0);
    PyObject *v3 = mk_int(x1), *v4 = mk_int(y1);
    if (!t || !v0 || !v1 || !v2 || !v3 || !v4) {
        Py_XDECREF(t); Py_XDECREF(v0); Py_XDECREF(v1);
        Py_XDECREF(v2); Py_XDECREF(v3); Py_XDECREF(v4);
        if (!PyErr_Occurred()) PyErr_NoMemory();
        return -1;
    }
    PyTuple_SET_ITEM(t, 0, v0);
    PyTuple_SET_ITEM(t, 1, v1);
    PyTuple_SET_ITEM(t, 2, v2);
    PyTuple_SET_ITEM(t, 3, v3);
    PyTuple_SET_ITEM(t, 4, v4);
    int rc = PyList_Append(nb->rects, t);
    Py_DECREF(t);
    return rc;
}

static int nb_append_list(PyObject *list, PyObject *item) {
    if (!item) return -1;
    int rc = PyList_Append(list, item);
    Py_DECREF(item);
    return rc;
}

static int nb_emit_special(Ctx *c, NetBuild *nb, const FormInfo *fi, TokVec *tv) {
    size_t np = tv->len;
    if (fi->has_via) {
        nb->via_points += (long long)np;
        PyObject *lay = NULL;
        if (fi->has_layer) {
            lay = mk_str(fi->layer, fi->layer_len);
            if (!lay) return -1;
            PyObject *old = PyDict_GetItem(nb->via_by_layer, lay);
            long long cnt = old ? PyLong_AsLongLong(old) : 0;
            PyObject *nv = mk_int(cnt + (long long)np);
            int rc = nv ? PyDict_SetItem(nb->via_by_layer, lay, nv) : -1;
            Py_XDECREF(nv);
            if (rc < 0) { Py_DECREF(lay); return -1; }
        }
        /* rects still recorded using the width-branch layer (None for a via form) */
        for (size_t i = 0; i < tv->rects_len; i++) {
            Rect *r = &tv->rects[i];
            if (nb_add_rect_obj(nb, fi->has_layer ? lay : NULL,
                                r->x0, r->y0, r->x1, r->y1) < 0) {
                Py_XDECREF(lay);
                return -1;
            }
        }
        c->n_rects += (long long)tv->rects_len;
        Py_XDECREF(lay);
        return 0;
    }
    const char *layer = NULL; size_t llen = 0;
    PyObject *shape_obj = NULL;
    if (fi->has_rect_layer) {
        layer = fi->rect_layer; llen = fi->rect_layer_len;
        shape_obj = Py_NewRef(Str_RECT);
    } else if (fi->has_poly_layer) {
        layer = fi->poly_layer; llen = fi->poly_layer_len;
        shape_obj = Py_NewRef(Str_POLYGON);
    } else if (fi->has_layer) {
        layer = fi->layer; llen = fi->layer_len;
        shape_obj = Py_NewRef(Str_PATH);
    } else {
        return unsup(c, "special form has neither layer nor shape branch");
    }
    PyObject *lay = mk_str(layer, llen);
    if (!lay) { Py_DECREF(shape_obj); return -1; }
    PyObject *width_obj = NULL;
    if (fi->has_width) {
        int64_t w = 0;
        if (!parse_uint_slice(fi->width, fi->width_len, &w)) {
            Py_DECREF(lay); Py_DECREF(shape_obj);
            unsup(c, "width parse");
            return -1;
        }
        width_obj = mk_int(w);
    } else {
        width_obj = Py_NewRef(Py_None);
    }
    if (!width_obj || !shape_obj) {
        Py_XDECREF(lay); Py_XDECREF(width_obj); Py_XDECREF(shape_obj);
        if (!PyErr_Occurred()) PyErr_NoMemory();
        return -1;
    }
    int rc = 0;
    /* For rects, the reference code appends the layer group (None unless width branch). */
    PyObject *rect_layer_obj = fi->has_layer ? lay : NULL;
    for (size_t i = 0; i < tv->rects_len; i++) {
        Rect *r = &tv->rects[i];
        if (nb_add_rect_obj(nb, rect_layer_obj, r->x0, r->y0, r->x1, r->y1) < 0) {
            rc = -1; goto done;
        }
    }
    c->n_rects += (long long)tv->rects_len;
    if (fi->has_poly_layer && np >= 3) {
        PyObject *pts = PyList_New(0);
        if (!pts) { rc = -1; goto done; }
        for (size_t i = 0; i < np; i++) {
            PyObject *pair = mk_pair(tv->v[i].x, tv->v[i].y);
            if (!pair || PyList_Append(pts, pair) < 0) {
                Py_XDECREF(pair); Py_DECREF(pts); rc = -1; goto done;
            }
            Py_DECREF(pair);
        }
        PyObject *poly = PyObject_CallFunctionObjArgs(Class_DefSPolygon, lay, pts, NULL);
        Py_DECREF(pts);
        if (nb_append_list(nb->polygons, poly) < 0) { rc = -1; goto done; }
    }
    if (np == 1) {
        if (tv->v[0].is_vpt) goto done;
        const ViaName *via = via_get(tv, 0);
        int64_t e0 = tv->v[0].has_ext ? tv->v[0].ext : 0;
        PyObject *w = make_swire(lay, width_obj,
                                 tv->v[0].x, tv->v[0].y, e0,
                                 tv->v[0].x, tv->v[0].y, e0, via, shape_obj);
        if (!w) {
            if (!PyErr_Occurred()) PyErr_NoMemory();
            rc = -1; goto done;
        }
        rc = nb_append_list(nb->swiring, w);
        goto done;
    }
    size_t via_pos = 0;
    for (size_t i = 0; i + 1 < np; i++) {
        if (tv->v[i + 1].is_vpt) {
            c->n_virtual++;
            nb->virtual_points++;
            continue;
        }
        Point *a = &tv->v[i], *b = &tv->v[i + 1];
        const ViaName *via = via_get_next(tv, i, &via_pos);
        int64_t e0 = a->has_ext ? a->ext : 0;
        int64_t e1 = b->has_ext ? b->ext : 0;
        PyObject *w = make_swire(lay, width_obj,
                                 a->x, a->y, e0, b->x, b->y, e1, via, shape_obj);
        if (!w) {
            if (!PyErr_Occurred()) PyErr_NoMemory();
            rc = -1; goto done;
        }
        if (nb_append_list(nb->swiring, w) < 0) { rc = -1; goto done; }
    }
done:
    Py_DECREF(lay);
    Py_DECREF(width_obj);
    Py_DECREF(shape_obj);
    return rc;
}

static int nb_emit_regular(Ctx *c, NetBuild *nb, const FormInfo *fi, TokVec *tv,
                           PyObject *net_rule, const char *tail, size_t tail_len) {
    PyObject *rule = fi->has_taper ? mk_str(fi->taper_rule, fi->taper_len)
                                   : Py_NewRef(net_rule);
    PyObject *lay = mk_str(fi->layer, fi->layer_len);
    if (!rule || !lay) {
        Py_XDECREF(rule); Py_XDECREF(lay);
        if (!PyErr_Occurred()) PyErr_NoMemory();
        return -1;
    }
    if (PySet_Add(c->layers_used, lay) < 0) {
        Py_DECREF(rule); Py_DECREF(lay);
        return -1;
    }
    int rc = 0;
    size_t np = tv->len;
    for (size_t i = 0; i < tv->rects_len; i++) {
        Rect *r = &tv->rects[i];
        if (nb_add_rect_obj(nb, lay, r->x0, r->y0, r->x1, r->y1) < 0) {
            rc = -1; goto done;
        }
    }
    c->n_rects += (long long)tv->rects_len;
    if (np == 1) {
        if (tv->v[0].is_vpt) goto done;
        const ViaName *via = via_get(tv, 0);
        PyObject *w = make_wire(lay, rule,
                                tv->v[0].x, tv->v[0].y, tv->v[0].x, tv->v[0].y, via);
        if (!w) {
            if (!PyErr_Occurred()) PyErr_NoMemory();
            rc = -1; goto done;
        }
        rc = nb_append_list(nb->wiring, w);
        goto done;
    }
    size_t via_pos = 0;
    for (size_t i = 0; i + 1 < np; i++) {
        if (tv->v[i + 1].is_vpt) {
            c->n_virtual++;
            nb->virtual_points++;
            continue;
        }
        Point *a = &tv->v[i], *b = &tv->v[i + 1];
        if (a->x != b->x && a->y != b->y && c->n_non_orthogonal < 5) {
            c->n_non_orthogonal++;
            size_t shown = tail_len < 200 ? tail_len : 200;
            int uses_star = memchr(tail, '*', tail_len) != NULL;
            size_t cap = 256 + fi->layer_len + nb->net_name_len + shown;
            char *tmp = (char *)malloc(cap);
            if (!tmp) { pymem(c); rc = -1; goto done; }
            int nw = snprintf(tmp, cap,
                "NOTE: non-orthogonal segment on %.*s in net %.*s: (%lld %lld) -> (%lld %lld)%s from: %.*s",
                (int)fi->layer_len, fi->layer,
                (int)nb->net_name_len, nb->net_name,
                (long long)a->x, (long long)a->y, (long long)b->x, (long long)b->y,
                uses_star ? " [form uses *]" : "",
                (int)shown, tail);
            size_t mlen = (nw >= 0) ? (size_t)nw : 0;
            if (mlen >= cap) mlen = cap - 1;
            PyObject *msg = (nw >= 0) ? mk_str(tmp, mlen) : NULL;
            free(tmp);
            if (!msg) { rc = -1; goto done; }
            PyObject *pres = PyObject_CallFunctionObjArgs(c->puts, msg, NULL);
            Py_DECREF(msg);
            if (!pres) { rc = -1; goto done; }
            Py_DECREF(pres);
        }
        const ViaName *via = via_get_next(tv, i, &via_pos);
        PyObject *w = make_wire(lay, rule, a->x, a->y, b->x, b->y, via);
        if (!w) {
            if (!PyErr_Occurred()) PyErr_NoMemory();
            rc = -1; goto done;
        }
        if (nb_append_list(nb->wiring, w) < 0) { rc = -1; goto done; }
    }
done:
    Py_DECREF(rule);
    Py_DECREF(lay);
    return rc;
}

/* Parse one net statement (already joined C string). */
static int parse_net_statement(Ctx *c, const char *stmt, size_t n, int special) {
    int kind = special ? 1 : 0;
    size_t first_pos = 0;
    FormInfo first_fi;
    size_t start;
    if (find_next_form(stmt, n, 0, n, kind, &start, &first_fi)) {
        /* start set */
    } else {
        start = n;
    }
    size_t cut = 0;
    size_t end = n;
    if (start < n && contains(stmt + start, n - start, "+")) {
        if (find_non_wiring_clause(stmt, n, start, &cut)) end = cut;
    }
    /* header = stmt[0:start] */
    size_t hp = 0;
    while (hp < start && is_ws((unsigned char)stmt[hp])) hp++;
    if (!(hp < start && stmt[hp] == '-')) return unsup(c, "net header missing '-'");
    hp++;
    if (!(hp < start && is_ws((unsigned char)stmt[hp]))) return unsup(c, "net header missing ws");
    while (hp < start && is_ws((unsigned char)stmt[hp])) hp++;
    size_t ns = hp;
    while (hp < start && is_name_char((unsigned char)stmt[hp])) hp++;
    if (hp == ns) return unsup(c, "net name empty");
    PyObject *name = mk_str(stmt + ns, hp - ns);
    if (!name) return -1;

    NetBuild nb;
    memset(&nb, 0, sizeof(nb));
    nb.c = c;
    nb.net_name = stmt + ns;
    nb.net_name_len = hp - ns;
    int new_net = 1;
    PyObject *net = NULL;
    if (c->net_sink == Py_None) {
        PyObject *existing = PyDict_GetItem(c->nets, name);
        if (existing) {
            net = Py_NewRef(existing);
            new_net = 0;
            nb.reused = 1;
        }
    }
    if (!net) {
        net = PyObject_CallFunctionObjArgs(Class_DefNet, name, NULL);
        if (!net) { Py_DECREF(name); return -1; }
        if (c->net_sink == Py_None) {
            if (PyDict_SetItem(c->nets, name, net) < 0) { Py_DECREF(net); Py_DECREF(name); return -1; }
        }
    }
    Py_DECREF(name);
    nb.net = net;
    nb.connect_pins = PyObject_GetAttrString(net, "connect_pins");
    nb.wiring = PyObject_GetAttrString(net, "wiring");
    nb.swiring = PyObject_GetAttrString(net, "swiring");
    nb.polygons = PyObject_GetAttrString(net, "polygons");
    nb.rects = PyObject_GetAttrString(net, "rects");
    nb.via_by_layer = PyObject_GetAttrString(net, "via_points_by_layer");
    if (!nb.connect_pins || !nb.wiring || !nb.swiring || !nb.polygons ||
        !nb.rects || !nb.via_by_layer) goto fail_net;
    /* Existing attributes (for reused nets, or defaults for new net). */
    {
        PyObject *tmp = PyObject_GetAttrString(net, "is_special");
        if (!tmp) goto fail_net;
        nb.is_special = PyObject_IsTrue(tmp);
        Py_DECREF(tmp);
        tmp = PyObject_GetAttrString(net, "via_points");
        if (!tmp) goto fail_net;
        nb.via_points = PyLong_AsLongLong(tmp);
        Py_DECREF(tmp);
        tmp = PyObject_GetAttrString(net, "virtual_points");
        if (!tmp) goto fail_net;
        nb.virtual_points = PyLong_AsLongLong(tmp);
        Py_DECREF(tmp);
    }
    PyObject *use_attr = PyObject_GetAttrString(net, "use");
    if (use_attr && use_attr != Py_None) {
        nb.use = use_attr; nb.has_use = 1;
    } else {
        nb.use = NULL; nb.has_use = 0;
        Py_XDECREF(use_attr);
    }
    if (special) nb.is_special = 1;

    /* connections from header (before wiring) */
    {
        size_t p = 0;
        while (p < start) {
            if (stmt[p] == '(') {
                size_t q = p + 1;
                if (q < start && is_ws((unsigned char)stmt[q])) {
                    while (q < start && is_ws((unsigned char)stmt[q])) q++;
                    size_t is = q;
                    while (q < start && is_name_char((unsigned char)stmt[q])) q++;
                    size_t il = q - is;
                    if (il > 0 && q < start && is_ws((unsigned char)stmt[q])) {
                        while (q < start && is_ws((unsigned char)stmt[q])) q++;
                        size_t ts = q;
                        while (q < start && is_name_char((unsigned char)stmt[q])) q++;
                        size_t tl = q - ts;
                        if (tl > 0) {
                            size_t r = q;
                            while (r < start && is_ws((unsigned char)stmt[r])) r++;
                            if (r > q && r < start && stmt[r] == ')') {
                                PyObject *s;
                                if (il == 3 && memcmp(stmt + is, "PIN", 3) == 0) {
                                    s = mk_str(stmt + ts, tl);
                                } else {
                                    size_t len = il + 1 + tl;
                                    char *tmp = (char *)malloc(len);
                                    if (!tmp) { pymem(c); goto fail_net; }
                                    memcpy(tmp, stmt + is, il);
                                    tmp[il] = '/';
                                    memcpy(tmp + il + 1, stmt + ts, tl);
                                    s = mk_str(tmp, len);
                                    free(tmp);
                                }
                                if (!s) goto fail_net;
                                if (PyList_Append(nb.connect_pins, s) < 0) { Py_DECREF(s); goto fail_net; }
                                Py_DECREF(s);
                                p = r + 1;
                                continue;
                            }
                        }
                    }
                }
            }
            p++;
        }
    }
    /* USE anywhere in statement */
    if (contains(stmt, n, "USE")) {
        for (size_t i = 0; i + 1 < n; i++) {
            if (stmt[i] != '+') continue;
            size_t q = i + 1;
            if (!(q < n && is_ws((unsigned char)stmt[q]))) continue;
            while (q < n && is_ws((unsigned char)stmt[q])) q++;
            if (q + 3 <= n && memcmp(stmt + q, "USE", 3) == 0 && q + 3 < n && is_ws((unsigned char)stmt[q + 3])) {
                size_t r = q + 3;
                while (r < n && is_ws((unsigned char)stmt[r])) r++;
                size_t vs = r;
                while (r < n && is_name_char((unsigned char)stmt[r])) r++;
                if (r > vs && in_list(stmt + vs, r - vs, USE_LIST)) {
                    Py_CLEAR(nb.use);
                    nb.use = mk_str(stmt + vs, r - vs);
                    if (!nb.use) goto fail_net;
                    nb.has_use = 1;
                    break;
                }
            }
        }
    }
    /* NONDEFAULTRULE anywhere in statement */
    PyObject *net_rule = Py_NewRef(Str_default);
    if (contains(stmt, n, "NONDEFAULTRULE")) {
        for (size_t i = 0; i + 1 < n; i++) {
            if (stmt[i] != '+') continue;
            size_t q = i + 1;
            if (!(q < n && is_ws((unsigned char)stmt[q]))) continue;
            while (q < n && is_ws((unsigned char)stmt[q])) q++;
            if (q + 14 <= n && memcmp(stmt + q, "NONDEFAULTRULE", 14) == 0 &&
                q + 14 < n && is_ws((unsigned char)stmt[q + 14])) {
                size_t r = q + 14;
                while (r < n && is_ws((unsigned char)stmt[r])) r++;
                size_t rs = r;
                while (r < n && is_name_char((unsigned char)stmt[r])) r++;
                if (r > rs) {
                    Py_DECREF(net_rule);
                    net_rule = mk_str(stmt + rs, r - rs);
                    if (!net_rule) goto fail_net;
                    break;
                }
            }
        }
    }

    tokvec_init(&nb.tv);
    LastCoord last = {0, 0, 0, 0};
    if (start < end) {
        size_t form_pos = start;
        FormInfo fi = first_fi;
        size_t cur = start;
        for (;;) {
            size_t prefix_end = fi.end;
            size_t next_pos = 0;
            FormInfo next_fi;
            int has_next = find_next_form(stmt, n, prefix_end, end, kind, &next_pos, &next_fi);
            size_t form_end = has_next ? next_pos : end;
            c->n_forms++;
            if (scan_tail(c, stmt + prefix_end, form_end - prefix_end, &last, &nb.tv) < 0) {
                Py_DECREF(net_rule); goto fail_net;
            }
            c->n_points += (long long)nb.tv.len;
            if ((long long)nb.tv.len > c->points_max) c->points_max = (long long)nb.tv.len;
            if (special) {
                if (fi.has_poly_layer) {
                    PyObject *lay = mk_str(fi.poly_layer, fi.poly_layer_len);
                    if (!lay) { Py_DECREF(net_rule); goto fail_net; }
                    if (PySet_Add(c->layers_used, lay) < 0) { Py_DECREF(lay); Py_DECREF(net_rule); goto fail_net; }
                    Py_DECREF(lay);
                }
                if (fi.has_rect_layer) {
                    PyObject *lay = mk_str(fi.rect_layer, fi.rect_layer_len);
                    if (!lay) { Py_DECREF(net_rule); goto fail_net; }
                    if (PySet_Add(c->layers_used, lay) < 0) { Py_DECREF(lay); Py_DECREF(net_rule); goto fail_net; }
                    Py_DECREF(lay);
                }
                if (fi.has_layer) {
                    PyObject *lay = mk_str(fi.layer, fi.layer_len);
                    if (!lay) { Py_DECREF(net_rule); goto fail_net; }
                    if (PySet_Add(c->layers_used, lay) < 0) { Py_DECREF(lay); Py_DECREF(net_rule); goto fail_net; }
                    Py_DECREF(lay);
                }
                if (nb_emit_special(c, &nb, &fi, &nb.tv) < 0) { Py_DECREF(net_rule); goto fail_net; }
            } else {
                if (nb_emit_regular(c, &nb, &fi, &nb.tv, net_rule,
                                    stmt + prefix_end, form_end - prefix_end) < 0) {
                    Py_DECREF(net_rule); goto fail_net;
                }
            }
            form_pos = next_pos;
            (void)form_pos;
            if (!has_next) break;
            fi = next_fi;
            cur = next_pos;
        }
    }
    Py_CLEAR(net_rule);

    /* Commit updated net attributes. */
    {
        PyObject *b = nb.is_special ? Py_True : Py_False;
        if (PyObject_SetAttrString(net, "is_special", b) < 0) goto fail_net;
        PyObject *use_obj = nb.has_use ? nb.use : Py_None;
        if (PyObject_SetAttrString(net, "use", use_obj) < 0) goto fail_net;
        PyObject *vp = mk_int(nb.via_points);
        PyObject *vpt = mk_int(nb.virtual_points);
        if (!vp || !vpt) { Py_XDECREF(vp); Py_XDECREF(vpt); goto fail_net; }
        int rc1 = PyObject_SetAttrString(net, "via_points", vp);
        int rc2 = PyObject_SetAttrString(net, "virtual_points", vpt);
        Py_DECREF(vp); Py_DECREF(vpt);
        if (rc1 < 0 || rc2 < 0) goto fail_net;
    }
    /* Call sink or release local refs. */
    if (c->net_sink != Py_None) {
        PyObject *dbu = mk_int(c->db_unit);
        if (!dbu) goto fail_net;
        PyObject *res = PyObject_CallFunctionObjArgs(c->net_sink, net, dbu, c->ndrs, NULL);
        Py_DECREF(dbu);
        if (!res) goto fail_net;
        Py_DECREF(res);
    }
    if (nb.use) Py_DECREF(nb.use);
    Py_DECREF(nb.connect_pins); Py_DECREF(nb.wiring); Py_DECREF(nb.swiring);
    Py_DECREF(nb.polygons); Py_DECREF(nb.rects); Py_DECREF(nb.via_by_layer);
    tokvec_free(&nb.tv);
    Py_DECREF(net);
    return 0;

fail_net:
    if (c->net_sink != Py_None && net) { /* net was local */ }
    if (nb.use) Py_DECREF(nb.use);
    Py_XDECREF(nb.connect_pins); Py_XDECREF(nb.wiring); Py_XDECREF(nb.swiring);
    Py_XDECREF(nb.polygons); Py_XDECREF(nb.rects); Py_XDECREF(nb.via_by_layer);
    tokvec_free(&nb.tv);
    Py_XDECREF(net);
    return -1;
}

/* ---------------- 7. statement reader ---------------- */

static int read_statement(Ctx *c, Line first, Buf *out, Line *next_line) {
    out->data = NULL; out->len = out->cap = 0;
    Line line = first;
    long long lines = 1;
    int first_line = 1;
    for (;;) {
        int has_semi = memchr(line.p, ';', line.n) != NULL;
        if (has_semi) {
            const char *semi = (const char *)memchr(line.p, ';', line.n);
            size_t cut = (size_t)(semi - line.p);
            if (!first_line && buf_append_char(out, ' ') < 0) { buf_free(out); return pymem(c); }
            if (buf_append(out, line.p, cut) < 0) { buf_free(out); return pymem(c); }
            first_line = 0;
            if (lines > c->statement_lines_max) c->statement_lines_max = lines;
            if ((long long)out->len > c->statement_chars_max) c->statement_chars_max = (long long)out->len;
            if (read_line(c, next_line) < 0) { buf_free(out); return -1; }
            return 0;
        }
        /* append current line fully */
        if (!first_line && buf_append_char(out, ' ') < 0) { buf_free(out); return pymem(c); }
        if (buf_append(out, line.p, line.n) < 0) { buf_free(out); return pymem(c); }
        first_line = 0;
        Line fetched;
        if (read_line(c, &fetched) < 0) { buf_free(out); return -1; }
        if (fetched.n == 0 || line_contains_end(fetched.p, fetched.n)) {
            *next_line = fetched;
            if (lines > c->statement_lines_max) c->statement_lines_max = lines;
            if ((long long)out->len > c->statement_chars_max) c->statement_chars_max = (long long)out->len;
            return 0;
        }
        line = fetched;
        lines++;
    }
}

/* ---------------- 8. section helpers and handlers ---------------- */

static int parse_design_line(Ctx *c, Line line) {
    size_t p = 6; /* DESIGN */
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) return unsup(c, "bad DESIGN");
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t ns = p;
    while (p < line.n && !is_ws((unsigned char)line.p[p]) && line.p[p] != ';') p++;
    if (p == ns) return unsup(c, "empty DESIGN");
    size_t ne = p;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) return unsup(c, "DESIGN missing ;");
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (!(p < line.n && line.p[p] == ';')) return unsup(c, "DESIGN missing ;");
    Py_CLEAR(c->design_name);
    c->design_name = mk_str(line.p + ns, ne - ns);
    if (!c->design_name) return -1;
    c->have_design = 1;
    return 0;
}

static int parse_units_line(Ctx *c, Line line) {
    size_t p = 5; /* UNITS */
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 8 > line.n || memcmp(line.p + p, "DISTANCE", 8) != 0) return unsup(c, "bad UNITS");
    p += 8;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) return unsup(c, "bad UNITS");
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 7 > line.n || memcmp(line.p + p, "MICRONS", 7) != 0) return unsup(c, "bad UNITS");
    p += 7;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) return unsup(c, "bad UNITS");
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t ds = p;
    while (p < line.n && is_digit((unsigned char)line.p[p])) p++;
    if (p == ds || !(p < line.n && is_ws((unsigned char)line.p[p]))) return unsup(c, "bad UNITS");
    int64_t unit = 0;
    if (!parse_uint_slice(line.p + ds, p - ds, &unit)) return unsup(c, "bad UNITS unit");
    c->db_unit = unit;
    return 0;
}

#define DIEAREA_MAX_BYTES (1u << 20)

static int parse_diearea_line(Ctx *c, Line line) {
    /* Mirrors DefParser.__extractDieSize: the initial line must contain
     * DIEAREA followed by whitespace and '(', then raw physical lines are
     * concatenated through the first line containing ';'. Points are scanned
     * like re_pt.findall over the whole collected text (including anything
     * after ';' on the terminator line). */
    size_t p = 7; /* DIEAREA */
    if (!(p < line.n && is_ws((unsigned char)line.p[p])))
        return unsup(c, "bad DIEAREA");
    if (contains_end_design(line.p, line.n))
        return unsup(c, "bad DIEAREA");
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (!(p < line.n && line.p[p] == '('))
        return unsup(c, "bad DIEAREA");
    if (line.n > DIEAREA_MAX_BYTES)
        return unsup(c, "oversized DIEAREA");

    Buf content = {0};
    if (buf_append(&content, line.p, line.n) < 0)
        return pymem(c);
    int has_semi = memchr(line.p, ';', line.n) != NULL;
    while (!has_semi) {
        Line next;
        if (read_line(c, &next) < 0) { buf_free(&content); return -1; }
        if (next.n == 0 || contains_end_design(next.p, next.n)) {
            buf_free(&content);
            return unsup(c, "unterminated DIEAREA");
        }
        if (next.n > DIEAREA_MAX_BYTES || content.len > DIEAREA_MAX_BYTES - next.n) {
            buf_free(&content);
            return unsup(c, "oversized DIEAREA");
        }
        if (buf_append(&content, next.p, next.n) < 0) {
            buf_free(&content);
            return pymem(c);
        }
        has_semi = memchr(next.p, ';', next.n) != NULL;
    }

    PyObject *pts = PyList_New(0);
    if (!pts) { buf_free(&content); return -1; }
    const char *s = content.data ? content.data : "";
    size_t n = content.len;
    size_t i = 0;
    while (i < n) {
        if (s[i] != '(') { i++; continue; }
        size_t q = i + 1;
        if (!(q < n && is_ws((unsigned char)s[q]))) { i++; continue; }
        while (q < n && is_ws((unsigned char)s[q])) q++;
        size_t xs = q;
        if (q < n && s[q] == '-') q++;
        size_t xd = q;
        while (q < n && is_digit((unsigned char)s[q])) q++;
        if (q == xd) { i++; continue; }
        if (!(q < n && is_ws((unsigned char)s[q]))) { i++; continue; }
        size_t xl = q - xs;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        size_t ys = q;
        if (q < n && s[q] == '-') q++;
        size_t yd = q;
        while (q < n && is_digit((unsigned char)s[q])) q++;
        if (q == yd) { i++; continue; }
        if (!(q < n && is_ws((unsigned char)s[q]))) { i++; continue; }
        size_t yl = q - ys;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (!(q < n && s[q] == ')')) { i++; continue; }
        int64_t x = 0, y = 0;
        if (!parse_int_slice(s + xs, xl, &x) ||
            !parse_int_slice(s + ys, yl, &y)) {
            Py_DECREF(pts);
            buf_free(&content);
            return unsup(c, "bad DIEAREA coord");
        }
        PyObject *pair = mk_pair(x, y);
        if (!pair || PyList_Append(pts, pair) < 0) {
            Py_XDECREF(pair);
            Py_DECREF(pts);
            buf_free(&content);
            if (!PyErr_Occurred()) PyErr_NoMemory();
            return -1;
        }
        Py_DECREF(pair);
        i = q + 1;
    }
    buf_free(&content);

    Py_ssize_t np = PyList_GET_SIZE(pts);
    if (np < 2) { Py_DECREF(pts); return unsup(c, "too few DIEAREA points"); }
    /* compute width/height from min/max */
    int64_t minx = 0, maxx = 0, miny = 0, maxy = 0;
    PyObject *shape = NULL;
    if (np < 3) {
        PyObject *p0 = PyList_GET_ITEM(pts, 0), *p1 = PyList_GET_ITEM(pts, 1);
        int64_t x0 = PyLong_AsLongLong(PyTuple_GET_ITEM(p0, 0));
        int64_t y0 = PyLong_AsLongLong(PyTuple_GET_ITEM(p0, 1));
        int64_t x1 = PyLong_AsLongLong(PyTuple_GET_ITEM(p1, 0));
        int64_t y1 = PyLong_AsLongLong(PyTuple_GET_ITEM(p1, 1));
        shape = PyList_New(0);
        if (!shape) { Py_DECREF(pts); return -1; }
        int64_t coords[4][2] = {{x0, y0}, {x0, y1}, {x1, y1}, {x1, y0}};
        for (int k = 0; k < 4; k++) {
            PyObject *pair = mk_pair(coords[k][0], coords[k][1]);
            if (!pair || PyList_Append(shape, pair) < 0) {
                Py_XDECREF(pair); Py_DECREF(shape); Py_DECREF(pts);
                if (!PyErr_Occurred()) PyErr_NoMemory();
                return -1;
            }
            Py_DECREF(pair);
        }
        minx = x0 < x1 ? x0 : x1; maxx = x0 > x1 ? x0 : x1;
        miny = y0 < y1 ? y0 : y1; maxy = y0 > y1 ? y0 : y1;
    } else {
        shape = Py_NewRef(pts);
        for (Py_ssize_t k = 0; k < np; k++) {
            PyObject *pair = PyList_GET_ITEM(pts, k);
            int64_t x = PyLong_AsLongLong(PyTuple_GET_ITEM(pair, 0));
            int64_t y = PyLong_AsLongLong(PyTuple_GET_ITEM(pair, 1));
            if (k == 0) { minx = maxx = x; miny = maxy = y; }
            else {
                if (x < minx) minx = x; if (x > maxx) maxx = x;
                if (y < miny) miny = y; if (y > maxy) maxy = y;
            }
        }
    }
    uint64_t span_x = (uint64_t)maxx - (uint64_t)minx;
    uint64_t span_y = (uint64_t)maxy - (uint64_t)miny;
    if (span_x > (uint64_t)INT64_MAX || span_y > (uint64_t)INT64_MAX) {
        Py_DECREF(pts); Py_DECREF(shape);
        return unsup(c, "DIEAREA span overflow");
    }
    Py_CLEAR(c->die_area); Py_CLEAR(c->shape);
    c->die_area = pts; c->shape = shape;
    c->width = (int64_t)span_x; c->height = (int64_t)span_y;
    return 0;
}

static int parse_tracks_line(Ctx *c, Line line) {
    /* Strict canonical TRACKS parser matching re_track. */
    size_t p = 6; /* TRACKS */
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p >= line.n || (line.p[p] != 'X' && line.p[p] != 'Y')) goto unmatched_tracks;
    char dir = line.p[p++];
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t os = p;
    while (p < line.n && is_digit((unsigned char)line.p[p])) p++;
    int64_t offset = 0;
    if (p == os || !parse_uint_slice(line.p + os, p - os, &offset)) goto unmatched_tracks;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 2 > line.n || memcmp(line.p + p, "DO", 2) != 0) goto unmatched_tracks;
    p += 2;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t ns = p;
    while (p < line.n && is_digit((unsigned char)line.p[p])) p++;
    int64_t ntracks = 0;
    if (p == ns || !parse_uint_slice(line.p + ns, p - ns, &ntracks)) goto unmatched_tracks;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 4 > line.n || memcmp(line.p + p, "STEP", 4) != 0) goto unmatched_tracks;
    p += 4;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t ss = p;
    while (p < line.n && is_digit((unsigned char)line.p[p])) p++;
    int64_t step = 0;
    if (p == ss || !parse_uint_slice(line.p + ss, p - ss, &step)) goto unmatched_tracks;
    int64_t mask = 0;
    size_t save = p;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 4 <= line.n && memcmp(line.p + p, "MASK", 4) == 0 && p + 4 < line.n && is_ws((unsigned char)line.p[p + 4])) {
        p += 4;
        while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
        size_t ms = p;
        while (p < line.n && is_digit((unsigned char)line.p[p])) p++;
        if (p == ms || !parse_uint_slice(line.p + ms, p - ms, &mask)) goto unmatched_tracks;
        size_t sv = p;
        while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
        if (p + 8 <= line.n && memcmp(line.p + p, "SAMEMASK", 8) == 0 &&
            (p + 8 == line.n || is_ws((unsigned char)line.p[p + 8]) || line.p[p + 8] == ';')) {
            p += 8;
        } else p = sv;
    } else p = save;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    if (p + 5 > line.n || memcmp(line.p + p, "LAYER", 5) != 0) goto unmatched_tracks;
    p += 5;
    if (!(p < line.n && is_ws((unsigned char)line.p[p]))) goto unmatched_tracks;
    while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    size_t count = 0;
    while (p < line.n) {
        if (line.p[p] == ';') break;
        size_t ls = p;
        while (p < line.n && is_name_char((unsigned char)line.p[p])) p++;
        if (p == ls) break;
        size_t ll = p - ls;
        PyObject *layer = mk_str(line.p + ls, ll);
        PyObject *dir_s = PyUnicode_FromStringAndSize(&dir, 1);
        PyObject *of = mk_int(offset), *st = mk_int(step), *mk = mk_int(mask), *nin = mk_int(ntracks);
        if (!layer || !dir_s || !of || !st || !mk || !nin) {
            Py_XDECREF(layer); Py_XDECREF(dir_s); Py_XDECREF(of); Py_XDECREF(st); Py_XDECREF(mk); Py_XDECREF(nin);
            return -1;
        }
        PyObject *tr = PyObject_CallFunctionObjArgs(Class_DefTrack, layer, dir_s, of, st, mk, nin, NULL);
        Py_DECREF(layer); Py_DECREF(dir_s); Py_DECREF(of); Py_DECREF(st); Py_DECREF(mk); Py_DECREF(nin);
        if (!tr) return -1;
        int rc = PyList_Append(c->tracks, tr);
        Py_DECREF(tr);
        if (rc < 0) return -1;
        count++;
        while (p < line.n && is_ws((unsigned char)line.p[p])) p++;
    }
    if (count == 0) goto unmatched_tracks;
    return 0;
unmatched_tracks:
    {
        size_t a = 0, b = line.n;
        while (a < b && is_ws((unsigned char)line.p[a])) a++;
        while (b > a && is_ws((unsigned char)line.p[b - 1])) b--;
        const char *prefix = "WARNING: unrecognised TRACKS clause skipped: ";
        size_t plen = strlen(prefix);
        char *tmp = (char *)malloc(plen + (b - a) + 1);
        if (!tmp) return pymem(c);
        memcpy(tmp, prefix, plen);
        memcpy(tmp + plen, line.p + a, b - a);
        PyObject *msg = mk_str(tmp, plen + (b - a));
        free(tmp);
        if (!msg) return -1;
        PyObject *pres = PyObject_CallFunctionObjArgs(c->puts, msg, NULL);
        Py_DECREF(msg);
        if (!pres) return -1;
        Py_DECREF(pres);
        return 0;
    }
}

static int parse_ndr_statement(Ctx *c, const char *s, size_t n) {
    /* leading - NAME */
    size_t p = 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!(p < n && s[p] == '-')) return unsup(c, "NDR rule missing -");
    p++;
    if (!(p < n && is_ws((unsigned char)s[p]))) return unsup(c, "NDR rule missing ws");
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t rs = p;
    while (p < n && is_name_char((unsigned char)s[p])) p++;
    if (p == rs) return unsup(c, "NDR rule name");
    size_t rlen = p - rs;
    PyObject *rname = mk_str(s + rs, rlen);
    PyObject *rule = NULL;
    PyObject *layers = NULL;
    PyObject *unparsed = NULL;
    PyObject *lo = NULL;
    if (!rname) return -1;
    rule = PyObject_CallFunctionObjArgs(Class_DefNdrRule, rname, NULL);
    if (!rule) goto fail;
    layers = PyDict_New();
    unparsed = PyList_New(0);
    if (!layers || !unparsed) goto fail;
    int hardspacing = 0;
    /* Has HARDSPACING? search + HARDSPACING\b */
    for (size_t i = 0; i < n; i++) {
        if (s[i] != '+') continue;
        size_t q = i + 1;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (q + 11 <= n && memcmp(s + q, "HARDSPACING", 11) == 0 &&
            (q + 11 == n || !is_word_char((unsigned char)s[q + 11]))) {
            hardspacing = 1; break;
        }
    }
    /* unparsed clause keywords */
    for (size_t i = 0; i < n; i++) {
        if (s[i] != '+') continue;
        size_t q = i + 1;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        const char *clauses[] = {"VIA", "VIARULE", "MINCUTS", "PROPERTY", NULL};
        for (int k = 0; clauses[k]; k++) {
            size_t kl = strlen(clauses[k]);
            if (q + kl <= n && memcmp(s + q, clauses[k], kl) == 0 &&
                (q + kl == n || !is_word_char((unsigned char)s[q + kl]))) {
                PyObject *cs = PyUnicode_FromString(clauses[k]);
                if (!cs || PyList_Append(unparsed, cs) < 0) { Py_XDECREF(cs); goto fail; }
                Py_DECREF(cs);
                break;
            }
        }
    }
    /* + LAYER entries; body runs until next clause keyword layer/via/viarule/mincuts/hardspacing/property */
    for (size_t i = 0; i < n; i++) {
        if (s[i] != '+') continue;
        size_t q = i + 1;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (!(q + 5 <= n && memcmp(s + q, "LAYER", 5) == 0 &&
              (q + 5 == n || is_ws((unsigned char)s[q + 5])))) continue;
        q += 5;
        if (!(q < n && is_ws((unsigned char)s[q]))) { unsup(c, "NDR LAYER ws"); goto fail; }
        while (q < n && is_ws((unsigned char)s[q])) q++;
        const char *ly; size_t lylen;
        if (!parse_wire_layer(s, n, &q, &ly, &lylen)) { unsup(c, "NDR layer name"); goto fail; }
        size_t body_s = q;
        size_t body_e = n;
        /* find next clause starting '+' followed by keyword list */
        for (size_t j = q; j < n; j++) {
            if (s[j] != '+') continue;
            size_t r = j + 1;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            const char *stops[] = {"LAYER", "VIA", "VIARULE", "MINCUTS", "HARDSPACING", "PROPERTY", NULL};
            int hit = 0;
            for (int k = 0; stops[k]; k++) {
                size_t kl = strlen(stops[k]);
                if (r + kl <= n && memcmp(s + r, stops[k], kl) == 0 &&
                    (r + kl == n || !is_word_char((unsigned char)s[r + kl]))) { hit = 1; break; }
            }
            if (hit) { body_e = j; break; }
        }
        PyObject *lname = mk_str(ly, lylen);
        if (!lname) goto fail;
        lo = PyObject_CallFunctionObjArgs(Class_DefNdrLayer, lname, NULL);
        Py_DECREF(lname);
        if (!lo) goto fail;
        /* fields within body: DIAGWIDTH|SPACING|WIREEXT|WIDTH\s+value */
        size_t bp = body_s;
        while (bp < body_e) {
            const char *fields[] = {"DIAGWIDTH", "SPACING", "WIREEXT", "WIDTH", NULL};
            const char *attrs[] = {"diagwidth", "spacing", "wireext", "width"};
            int matched = 0;
            for (size_t k = bp; k < body_e && !matched; k++) {
                for (int f = 0; fields[f]; f++) {
                    size_t fl = strlen(fields[f]);
                    if (k + fl < body_e && memcmp(s + k, fields[f], fl) == 0 &&
                        is_ws((unsigned char)s[k + fl])) {
                        size_t vp = k + fl;
                        while (vp < body_e && is_ws((unsigned char)s[vp])) vp++;
                        size_t vs = vp;
                        if (vp < body_e && s[vp] == '-') vp++;
                        size_t d0 = vp;
                        while (vp < body_e && is_digit((unsigned char)s[vp])) vp++;
                        int has_digits = vp > d0;
                        int has_dot = 0;
                        if (vp < body_e && s[vp] == '.') {
                            has_dot = 1;
                            vp++;
                            while (vp < body_e && is_digit((unsigned char)s[vp])) vp++;
                        }
                        if (has_digits) {
                            size_t vl = vp - vs;
                            char tmp[64];
                            if (vl >= sizeof(tmp)) { unsup(c, "NDR value too long"); goto fail; }
                            memcpy(tmp, s + vs, vl); tmp[vl] = '\0';
                            PyObject *val;
                            if (has_dot) {
                                double dv = strtod(tmp, NULL);
                                if (!(dv >= -9e18 && dv <= 9e18)) {
                                    unsup(c, "NDR value out of range");
                                    goto fail;
                                }
                                if (dv == (double)(long long)dv)
                                    val = mk_int((long long)dv);
                                else
                                    val = PyFloat_FromDouble(dv);
                            } else {
                                int64_t iv = 0;
                                if (!parse_int_slice(tmp, vl, &iv)) { unsup(c, "NDR int"); goto fail; }
                                val = mk_int(iv);
                            }
                            if (!val) goto fail;
                            int rc = PyObject_SetAttrString(lo, attrs[f], val);
                            Py_DECREF(val);
                            if (rc < 0) goto fail;
                            bp = vp;
                            matched = 1;
                            break;
                        }
                    }
                }
            }
            if (!matched) break;
        }
        PyObject *lkey = mk_str(ly, lylen);
        if (!lkey) goto fail;
        if (PyDict_SetItem(layers, lkey, lo) < 0) { Py_DECREF(lkey); goto fail; }
        Py_DECREF(lkey);
        Py_CLEAR(lo);
        i = (body_e > q ? body_e - 1 : q);
    }
    if (PyDict_Size(layers) == 0) {
        PyObject *msg = PyUnicode_FromFormat(
            "WARNING: non-default rule %R names no readable layer; nets using it fall back to the layer defaults",
            rname);
        if (!msg) goto fail;
        PyObject *pres = PyObject_CallFunctionObjArgs(c->puts, msg, NULL);
        Py_DECREF(msg);
        if (!pres) goto fail;
        Py_DECREF(pres);
        /* keep the empty rule, as the baseline does */
    }
    {
        PyObject *h = hardspacing ? Py_True : Py_False;
        if (PyObject_SetAttrString(rule, "hardspacing", h) < 0) goto fail;
        if (PyObject_SetAttrString(rule, "layers", layers) < 0) goto fail;
        if (PyObject_SetAttrString(rule, "unparsed", unparsed) < 0) goto fail;
    }
    {
        PyObject *rn = mk_str(s + rs, rlen);
        if (!rn) goto fail;
        if (PyDict_SetItem(c->ndrs, rn, rule) < 0) { Py_DECREF(rn); goto fail; }
        Py_DECREF(rn);
    }
    Py_DECREF(rname); Py_DECREF(layers); Py_DECREF(unparsed); Py_DECREF(rule);
    return 0;
fail:
    Py_XDECREF(lo);
    Py_XDECREF(rname); Py_XDECREF(layers); Py_XDECREF(unparsed); Py_XDECREF(rule);
    return -1;
}

/* ---------------- 8b. NDR/components/pins/net section handlers ---------------- */

static int skip_property_section(Ctx *c, Line line) {
    Line cur = line;
    for (;;) {
        if (cur.n == 0 || contains_end_design(cur.p, cur.n)) return 0;
        /* re_end_property_definition = END\s+PROPERTYDEFINITIONS */
        int is_end = 0;
        for (size_t i = 0; i + 3 <= cur.n; i++) {
            if (memcmp(cur.p + i, "END", 3) == 0) {
                size_t j = i + 3;
                while (j < cur.n && is_ws((unsigned char)cur.p[j])) j++;
                if (j > i + 3 && j + 19 <= cur.n && memcmp(cur.p + j, "PROPERTYDEFINITIONS", 19) == 0) { is_end = 1; break; }
            }
        }
        if (is_end) return 0;
        if (read_line(c, &cur) < 0) return -1;
    }
}

typedef struct {
    const char *comp; size_t clen;
    const char *model; size_t mlen;
    const char *source; size_t slen; int has_source;
    const char *pstatus; size_t plen;
    int64_t x, y;
    const char *orient; size_t olen;
} CompFields;

static int parse_component_canonical(const char *s, size_t n, CompFields *out) {
    size_t p = 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!(p + 1 < n && s[p] == '-' && s[p + 1] == ' ')) return 0;
    for (size_t i = p; i < n; i++) {
        if (s[i] == '\t') return 0;
        if (i + 1 < n && s[i] == ' ' && s[i + 1] == ' ') return 0;
    }
    typedef struct { const char *p; size_t n; } Tok;
    Tok toks[64]; int nt = 0;
    size_t i = p;
    while (i < n) {
        while (i < n && is_ws((unsigned char)s[i])) i++;
        if (i >= n) break;
        size_t st = i;
        while (i < n && !is_ws((unsigned char)s[i])) i++;
        if (nt >= 64) return 0;
        toks[nt].p = s + st; toks[nt].n = i - st; nt++;
    }
    if (nt < 5 || !(toks[3].n == 1 && toks[3].p[0] == '+')) return 0;
    int idx = 4;
    const char *source = NULL; size_t slen = 0; int has_source = 0;
    if (toks[idx].n == 6 && memcmp(toks[idx].p, "SOURCE", 6) == 0) {
        idx++;
        if (idx >= nt || !in_list(toks[idx].p, toks[idx].n, SOURCE_LIST)) return 0;
        source = toks[idx].p; slen = toks[idx].n; has_source = 1;
        idx++;
        if (idx >= nt || !(toks[idx].n == 1 && toks[idx].p[0] == '+')) return 0;
        idx++;
    }
    if (idx >= nt || !in_list(toks[idx].p, toks[idx].n, PSTATUS_LIST)) return 0;
    const char *pstatus = toks[idx].p; size_t plen = toks[idx].n;
    int64_t x = 0, y = 0;
    const char *orient = "N"; size_t olen = 1;
    if (!(plen == 8 && memcmp(pstatus, "UNPLACED", 8) == 0)) {
        idx++;
        if (idx + 4 >= nt) return 0;
        if (!(toks[idx].n == 1 && toks[idx].p[0] == '(') ||
            !(toks[idx + 3].n == 1 && toks[idx + 3].p[0] == ')')) return 0;
        const Tok *tx = &toks[idx + 1], *ty = &toks[idx + 2];
        if (tx->n == 0 || ty->n == 0 || tx->p[0] == '+' || ty->p[0] == '+' ||
            memchr(tx->p, '_', tx->n) || memchr(ty->p, '_', ty->n)) return 0;
        if (!parse_int_slice(tx->p, tx->n, &x) || !parse_int_slice(ty->p, ty->n, &y)) return 0;
        const Tok *ot = &toks[idx + 4];
        if (!in_list(ot->p, ot->n, ORIENT_CODES)) return 0;
        orient = ot->p; olen = ot->n;
    }
    out->comp = toks[1].p; out->clen = toks[1].n;
    out->model = toks[2].p; out->mlen = toks[2].n;
    out->source = source; out->slen = slen; out->has_source = has_source;
    out->pstatus = pstatus; out->plen = plen;
    out->x = x; out->y = y;
    out->orient = orient; out->olen = olen;
    return 1;
}

static int pin_parse_pt(const char *s, size_t n, size_t *p, int64_t *x, int64_t *y);

static int parse_component_general(const char *s, size_t n, CompFields *out) {
    /* Fallback mirror of CompiledRe.re_component.search for non-canonical lines. */
    for (size_t p = 0; p < n; p++) {
        if (s[p] != '-') continue;
        size_t q = p + 1;
        if (!(q < n && is_ws((unsigned char)s[q]))) continue;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        size_t cs = q;
        while (q < n && !is_ws((unsigned char)s[q])) q++;
        if (q == cs || !(q < n && is_ws((unsigned char)s[q]))) continue;
        size_t cl = q - cs;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        size_t ms = q;
        while (q < n && !is_ws((unsigned char)s[q])) q++;
        if (q == ms || !(q < n && is_ws((unsigned char)s[q]))) continue;
        size_t ml = q - ms;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        const char *source = NULL; size_t sl = 0; int has_src = 0;
        /* optional SOURCE literal `+ SOURCE enum\s+` */
        {
            size_t save = q;
            if (q + 9 <= n && memcmp(s + q, "+ SOURCE ", 9) == 0) {
                size_t r = q + 9;
                const char *srcs[] = {"NETLIST", "DIST", "USER", "TIMING", NULL};
                int ok = 0;
                for (int k = 0; srcs[k]; k++) {
                    size_t kl = strlen(srcs[k]);
                    if (r + kl <= n && memcmp(s + r, srcs[k], kl) == 0 &&
                        r + kl < n && is_ws((unsigned char)s[r + kl])) {
                        size_t e = r + kl;
                        while (e < n && is_ws((unsigned char)s[e])) e++;
                        source = s + r; sl = kl; has_src = 1;
                        q = e; ok = 1; break;
                    }
                }
                if (!ok) q = save;
            }
        }
        /* PSTATUS literal `+ ` plus enum alternation (prefix allowed, regex-like) */
        if (!(q + 2 <= n && s[q] == '+' && s[q + 1] == ' ')) continue;
        size_t st = q + 2;
        const char *sts[] = {"FIXED", "COVER", "PLACED", "UNPLACED", NULL};
        const char *pstatus = NULL; size_t pl = 0;
        for (int k = 0; sts[k]; k++) {
            size_t kl = strlen(sts[k]);
            if (st + kl <= n && memcmp(s + st, sts[k], kl) == 0) {
                pstatus = sts[k]; pl = kl; break;
            }
        }
        if (!pstatus) continue;
        q = st + pl;
        int64_t x = 0, y = 0;
        const char *orient = "N"; size_t olen = 1;
        int has_place = 0;
        size_t after_status = q;
        if (q < n && is_ws((unsigned char)s[q])) {
            size_t r = q;
            while (r < n && is_ws((unsigned char)s[r])) r++;
            size_t rp = r;
            int64_t px = 0, py = 0;
            if (pin_parse_pt(s, n, &rp, &px, &py)) {
                if (rp < n && is_ws((unsigned char)s[rp])) {
                    while (rp < n && is_ws((unsigned char)s[rp])) rp++;
                    const char *ori = NULL; size_t ol = 0;
                    for (int k = 0; ORIENT_CODES[k]; k++) {
                        size_t kl = strlen(ORIENT_CODES[k]);
                        if (rp + kl <= n && memcmp(s + rp, ORIENT_CODES[k], kl) == 0) {
                            ori = s + rp; ol = kl; break;
                        }
                    }
                    if (ori) {
                        x = px; y = py; orient = ori; olen = ol;
                        has_place = 1; q = rp + ol;
                    }
                }
            }
        }
        if (!has_place) q = after_status;
        if (pl == 8 && memcmp(pstatus, "UNPLACED", 8) == 0) {
            x = 0; y = 0; orient = "N"; olen = 1;
        } else if (!has_place) {
            /* baseline would call int(None); leave to Python fallback */
            return -2;
        }
        out->comp = s + cs; out->clen = cl;
        out->model = s + ms; out->mlen = ml;
        out->source = source; out->slen = sl; out->has_source = has_src;
        out->pstatus = pstatus; out->plen = pl;
        out->x = x; out->y = y;
        out->orient = orient; out->olen = olen;
        return 1;
    }
    return 0;
}

static int extract_components(Ctx *c, Line header) {
    (void)header;
    Line cur;
    if (read_line(c, &cur) < 0) return -1;
    while (cur.n && !contains(cur.p, cur.n, "END COMPONENTS")) {
        if (!c->skip_comp) {
            size_t p = 0;
            while (p < cur.n && is_ws((unsigned char)cur.p[p])) p++;
            if (p < cur.n && cur.p[p] != '#') {
                CompFields cf;
                int m = parse_component_canonical(cur.p, cur.n, &cf);
                if (!m) m = parse_component_general(cur.p, cur.n, &cf);
                if (m == -2) return unsup(c, "placed component without placement");
                if (m == 1) {
                    int accept = 1;
                    if (c->ignore_phy) {
                        if (cf.has_source && cf.slen == 4 && memcmp(cf.source, "DIST", 4) == 0) accept = 0;
                        if (cf.plen == 5 && memcmp(cf.pstatus, "COVER", 5) == 0) accept = 0;
                    }
                    if (c->ignore_filler) {
                        const char *mname = cf.model; size_t ml = cf.mlen;
                        if ((ml >= 4 && memcmp(mname, "FILL", 4) == 0) ||
                            (ml >= 4 && memcmp(mname, "DCAP", 4) == 0) ||
                            (ml >= 5 && memcmp(mname, "GDCAP", 5) == 0)) accept = 0;
                    }
                    if (accept) {
                        if (c->component_sink != Py_None) {
                            PyObject *args[8];
                            args[0] = mk_str(cf.comp, cf.clen);
                            args[1] = mk_str(cf.model, cf.mlen);
                            args[2] = cf.has_source ? mk_str(cf.source, cf.slen) : Py_NewRef(Py_None);
                            args[3] = mk_str(cf.pstatus, cf.plen);
                            args[4] = mk_int(cf.x); args[5] = mk_int(cf.y);
                            args[6] = mk_str(cf.orient, cf.olen);
                            args[7] = mk_int(c->db_unit);
                            int bad = 0;
                            for (int a = 0; a < 8; a++) if (!args[a]) bad = 1;
                            PyObject *res = NULL;
                            if (!bad) res = PyObject_CallFunctionObjArgs(c->component_sink,
                                args[0], args[1], args[2], args[3], args[4], args[5], args[6], args[7], NULL);
                            for (int a = 0; a < 8; a++) Py_XDECREF(args[a]);
                            if (bad) return -1;
                            if (!res) return -1;
                            Py_DECREF(res);
                        } else {
                            PyObject *comp = make_component(cf.comp, cf.clen, cf.model, cf.mlen,
                                cf.source, cf.slen, cf.has_source, cf.pstatus, cf.plen,
                                cf.x, cf.y, cf.orient, cf.olen);
                            if (!comp) return -1;
                            PyObject *key = mk_str(cf.comp, cf.clen);
                            int rc = key ? PyDict_SetItem(c->components, key, comp) : -1;
                            Py_XDECREF(key); Py_DECREF(comp);
                            if (rc < 0) return -1;
                        }
                    }
                }
            }
        }
        if (read_line(c, &cur) < 0) return -1;
    }
    return 0;
}

static int extract_ndr(Ctx *c, Line header) {
    Line cur = header;
    while (cur.n && !contains(cur.p, cur.n, "END NONDEFAULTRULES")) {
        /* rule start re_ndr_rule starts optional ws - ws NAME */
        size_t p = 0;
        while (p < cur.n && is_ws((unsigned char)cur.p[p])) p++;
        int is_rule = 0;
        if (p < cur.n && cur.p[p] == '-') {
            size_t q = p + 1;
            if (q < cur.n && is_ws((unsigned char)cur.p[q])) {
                while (q < cur.n && is_ws((unsigned char)cur.p[q])) q++;
                if (q < cur.n && is_name_char((unsigned char)cur.p[q])) is_rule = 1;
            }
        }
        if (is_rule) {
            Buf stmt; Line next;
            if (read_statement(c, cur, &stmt, &next) < 0) return -1;
            int rc = parse_ndr_statement(c, stmt.data ? stmt.data : "", stmt.len);
            buf_free(&stmt);
            if (rc < 0) return -1;
            cur = next;
        } else {
            if (read_line(c, &cur) < 0) return -1;
        }
    }
    return 0;
}

/* Try to match re_pin against a collected pin statement; ignore if no match. */
static int pin_parse_pt(const char *s, size_t n, size_t *p, int64_t *x, int64_t *y) {
    size_t q = *p;
    if (!(q < n && s[q] == '(')) return 0;
    q++;
    if (!(q < n && is_ws((unsigned char)s[q]))) return 0;
    while (q < n && is_ws((unsigned char)s[q])) q++;
    size_t xs = q;
    if (q < n && s[q] == '-') q++;
    size_t ds = q;
    while (q < n && is_digit((unsigned char)s[q])) q++;
    if (q == ds) return 0;
    size_t xl = q - xs;
    if (!(q < n && is_ws((unsigned char)s[q]))) return 0;
    while (q < n && is_ws((unsigned char)s[q])) q++;
    size_t ys = q;
    if (q < n && s[q] == '-') q++;
    ds = q;
    while (q < n && is_digit((unsigned char)s[q])) q++;
    if (q == ds) return 0;
    size_t yl = q - ys;
    if (!(q < n && is_ws((unsigned char)s[q]))) return 0;
    while (q < n && is_ws((unsigned char)s[q])) q++;
    if (!(q < n && s[q] == ')')) return 0;
    q++;
    if (!parse_int_slice(s + xs, xl, x) || !parse_int_slice(s + ys, yl, y)) return 0;
    *p = q;
    return 1;
}

static int try_pin_statement(Ctx *c, const char *s, size_t n, PyObject **out) {
    (void)c;
    *out = NULL;
    size_t p = 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!(p < n && s[p] == '-')) return 0;
    p++;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t pns = p;
    while (p < n && (is_alpha((unsigned char)s[p]) || is_digit((unsigned char)s[p]) ||
                     s[p] == '_' || s[p] == '[' || s[p] == ']')) p++;
    if (p == pns) return 0;
    size_t pnl = p - pns;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    /* optional + NET name */
    if (p < n && s[p] == '+') {
        size_t q = p + 1;
        while (q < n && is_ws((unsigned char)s[q])) q++;
        if (q + 3 <= n && memcmp(s + q, "NET", 3) == 0 && q + 3 < n && is_ws((unsigned char)s[q + 3])) {
            q += 3;
            while (q < n && is_ws((unsigned char)s[q])) q++;
            size_t ns = q;
            while (q < n && (is_alpha((unsigned char)s[q]) || is_digit((unsigned char)s[q]) ||
                             s[q] == '_' || s[q] == '[' || s[q] == ']')) q++;
            if (q == ns || !(q < n && is_ws((unsigned char)s[q]))) return 0;
            while (q < n && is_ws((unsigned char)s[q])) q++;
            p = q;
        }
    }
    /* + DIRECTION enum */
    if (!(p < n && s[p] == '+')) return 0;
    p++;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (p + 9 > n || memcmp(s + p, "DIRECTION", 9) != 0) return 0;
    p += 9;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t ds = p;
    while (p < n && is_alpha((unsigned char)s[p])) p++;
    if (p == ds || !in_list(s + ds, p - ds, DIRECTION_LIST)) return 0;
    size_t dl = p - ds;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    /* + USE enum */
    if (!(p < n && s[p] == '+')) return 0;
    p++;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (p + 3 > n || memcmp(s + p, "USE", 3) != 0) return 0;
    p += 3;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t us = p;
    while (p < n && is_alpha((unsigned char)s[p])) p++;
    if (p == us || !in_list(s + us, p - us, USE_LIST)) return 0;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    /* + LAYER layer */
    if (!(p < n && s[p] == '+')) return 0;
    p++;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (p + 5 > n || memcmp(s + p, "LAYER", 5) != 0) return 0;
    p += 5;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    size_t ls = p;
    while (p < n && is_name_char((unsigned char)s[p])) p++;
    if (p == ls) return 0;
    size_t ll = p - ls;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    int64_t x0 = 0, y0 = 0, x1 = 0, y1 = 0, x2 = 0, y2 = 0;
    if (!pin_parse_pt(s, n, &p, &x0, &y0)) return 0;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!pin_parse_pt(s, n, &p, &x1, &y1)) return 0;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    /* literal '+ ' PSTATUS */
    if (!(p + 1 < n && s[p] == '+' && s[p + 1] == ' ')) return 0;
    p += 2;
    size_t sts = p;
    while (p < n && is_alpha((unsigned char)s[p])) p++;
    if (p == sts || !in_list(s + sts, p - sts, PSTATUS_LIST)) return 0;
    size_t stl = p - sts;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    if (!pin_parse_pt(s, n, &p, &x2, &y2)) return 0;
    if (!(p < n && is_ws((unsigned char)s[p]))) return 0;
    while (p < n && is_ws((unsigned char)s[p])) p++;
    const char *orient = NULL; size_t olen = 0;
    for (int k = 0; ORIENT_CODES[k]; k++) {
        size_t ol = strlen(ORIENT_CODES[k]);
        if (p + ol <= n && memcmp(s + p, ORIENT_CODES[k], ol) == 0) {
            orient = s + p; olen = ol; break;
        }
    }
    if (!orient) return 0;
    PyObject *pin = make_pin(s + pns, pnl, s + ds, dl, s + ls, ll,
                             s + sts, stl, x2, y2, orient, olen);
    if (!pin) return -1;
    *out = pin;
    return 1;
}

static int extract_pins(Ctx *c, Line header) {
    (void)header;
    Line line;
    if (read_line(c, &line) < 0) return -1;
    while (line.n && !contains(line.p, line.n, "END PINS")) {
        Buf pb = {0};
        if (buf_append(&pb, line.p, line.n) < 0) { buf_free(&pb); return pymem(c); }
        while (line.n && !memchr(line.p, ';', line.n)) {
            if (read_line(c, &line) < 0) { buf_free(&pb); return -1; }
            if (!line.n) break;
            size_t i = 0;
            while (i < line.n) {
                const char *nl = (const char *)memchr(line.p + i, '\n', line.n - i);
                size_t end = nl ? (size_t)(nl - line.p) : line.n;
                if (end > i && buf_append(&pb, line.p + i, end - i) < 0) {
                    buf_free(&pb); return pymem(c);
                }
                if (!nl) break;
                i = end + 1;
            }
        }
        PyObject *pin = NULL;
        if (try_pin_statement(c, pb.data ? pb.data : "", pb.len, &pin) < 0) { buf_free(&pb); return -1; }
        if (pin) {
            PyObject *key = PyObject_GetAttrString(pin, "pin_name");
            int rc = key ? PyDict_SetItem(c->pins, key, pin) : -1;
            Py_XDECREF(key); Py_DECREF(pin);
            if (rc < 0) { buf_free(&pb); return -1; }
        }
        buf_free(&pb);
        if (read_line(c, &line) < 0) return -1;
    }
    return 0;
}

/* ---------------- 9. main parser loop and entry point ---------------- */

static int parse_net_section(Ctx *c, Line header, int special) {
    /* declared count = first digit run anywhere in header */
    const char *num_p = NULL; size_t num_l = 0;
    for (size_t i = 0; i < header.n; i++) {
        if (is_digit((unsigned char)header.p[i])) {
            size_t j = i;
            while (j < header.n && is_digit((unsigned char)header.p[j])) j++;
            num_p = header.p + i; num_l = j - i;
            break;
        }
    }
    long long declared = -1;
    if (num_p) {
        int64_t v = 0;
        if (parse_uint_slice(num_p, num_l, &v)) declared = v;
    }
    if (special) c->declared_special_nets = declared;
    else c->declared_nets = declared;
    c->section_id = special ? 2 : 1;
    const char *end_marker = special ? "END SPECIALNETS" : "END NETS";
    Line cur = header;
    while (cur.n && !contains(cur.p, cur.n, end_marker)) {
        /* re_net.search: ^\s*-\s+NAME */
        size_t p = 0;
        int is_net = 0;
        while (p < cur.n && is_ws((unsigned char)cur.p[p])) p++;
        if (p < cur.n && cur.p[p] == '-') {
            size_t q = p + 1;
            if (q < cur.n && is_ws((unsigned char)cur.p[q])) {
                while (q < cur.n && is_ws((unsigned char)cur.p[q])) q++;
                if (q < cur.n && is_name_char((unsigned char)cur.p[q])) is_net = 1;
            }
        }
        if (is_net) {
            if (special) c->n_special_nets++;
            else c->n_nets++;
            Buf stmt; Line next;
            if (read_statement(c, cur, &stmt, &next) < 0) return -1;
            int rc = parse_net_statement(c, stmt.data ? stmt.data : "", stmt.len, special);
            buf_free(&stmt);
            if (rc < 0) return -1;
            cur = next;
        } else {
            if (read_line(c, &cur) < 0) return -1;
        }
    }
    return 0;
}

static int extract_blockages(Ctx *c, Line header) {
    Line cur = header;
    Buf content = {0};
    while (cur.n && !contains(cur.p, cur.n, "END BLOCKAGES")) {
        size_t i = 0;
        while (i < cur.n) {
            const char *nl = (const char *)memchr(cur.p + i, '\n', cur.n - i);
            size_t end = nl ? (size_t)(nl - cur.p) : cur.n;
            if (end > i && buf_append(&content, cur.p + i, end - i) < 0) {
                buf_free(&content); return pymem(c);
            }
            if (!nl) break;
            i = end + 1;
        }
        if (read_line(c, &cur) < 0) { buf_free(&content); return -1; }
    }
    /* split on ';' */
    const char *base = content.data ? content.data : "";
    size_t blen = content.len;
    size_t ss = 0;
    for (size_t i = 0; i <= blen; i++) {
        if (i == blen || base[i] == ';') {
            const char *st = base + ss;
            size_t sl = i - ss;
            /* re_blockage.search: LAYER\s+NAME\s+(POLYGON|RECT) */
            for (size_t p = 0; p + 5 <= sl; p++) {
                if (memcmp(st + p, "LAYER", 5) != 0) continue;
                size_t q = p + 5;
                if (!(q < sl && is_ws((unsigned char)st[q]))) continue;
                while (q < sl && is_ws((unsigned char)st[q])) q++;
                size_t ls = q;
                while (q < sl && is_name_char((unsigned char)st[q])) q++;
                if (q == ls) continue;
                size_t ll = q - ls;
                if (!(q < sl && is_ws((unsigned char)st[q]))) continue;
                while (q < sl && is_ws((unsigned char)st[q])) q++;
                const char *shape = NULL; size_t shl = 0;
                if (q + 7 <= sl && memcmp(st + q, "POLYGON", 7) == 0) { shape = "POLYGON"; shl = 7; q += 7; }
                else if (q + 4 <= sl && memcmp(st + q, "RECT", 4) == 0) { shape = "RECT"; shl = 4; q += 4; }
                else continue;
                /* collect points matching \(\s+(-?\d+)\s+(-?\d+)\s+\) */
                PyObject *pts = PyList_New(0);
                if (!pts) { buf_free(&content); return -1; }
                size_t r = q;
                while (r < sl) {
                    if (st[r] != '(') { r++; continue; }
                    size_t pp = r + 1;
                    if (!(pp < sl && is_ws((unsigned char)st[pp]))) { r++; continue; }
                    while (pp < sl && is_ws((unsigned char)st[pp])) pp++;
                    size_t xs = pp;
                    if (pp < sl && st[pp] == '-') pp++;
                    while (pp < sl && is_digit((unsigned char)st[pp])) pp++;
                    size_t xl = pp - xs;
                    if (!(pp < sl && is_ws((unsigned char)st[pp]))) { r++; continue; }
                    while (pp < sl && is_ws((unsigned char)st[pp])) pp++;
                    size_t ys = pp;
                    if (pp < sl && st[pp] == '-') pp++;
                    while (pp < sl && is_digit((unsigned char)st[pp])) pp++;
                    size_t yl = pp - ys;
                    if (!(pp < sl && is_ws((unsigned char)st[pp]))) { r++; continue; }
                    while (pp < sl && is_ws((unsigned char)st[pp])) pp++;
                    if (!(pp < sl && st[pp] == ')')) { r++; continue; }
                    int64_t x, y;
                    if (!parse_int_slice(st + xs, xl, &x) || !parse_int_slice(st + ys, yl, &y)) { r++; continue; }
                    PyObject *pair = mk_pair(x, y);
                    if (!pair || PyList_Append(pts, pair) < 0) { Py_XDECREF(pair); Py_DECREF(pts); buf_free(&content); return -1; }
                    Py_DECREF(pair);
                    r = pp + 1;
                }
                PyObject *lay = mk_str(st + ls, ll);
                PyObject *sh = mk_str(shape, shl);
                PyObject *blk = (lay && sh) ? PyObject_CallFunctionObjArgs(Class_DefBlockage, lay, sh, pts, NULL) : NULL;
                Py_XDECREF(lay); Py_XDECREF(sh); Py_DECREF(pts);
                if (!blk) { buf_free(&content); return -1; }
                int rc = PyList_Append(c->blockages, blk);
                Py_DECREF(blk);
                if (rc < 0) { buf_free(&content); return -1; }
                break;
            }
            ss = i + 1;
        }
    }
    buf_free(&content);
    return 0;
}

/* Result-building helpers (steal the value reference). */
static int dict_set_steal(PyObject *d, const char *key, PyObject *value) {
    if (!value) return -1;
    int rc = PyDict_SetItemString(d, key, value);
    Py_DECREF(value);
    return rc;
}

/* Entry: parse_chunks(chunks, skip_comp, parse_pin, parse_blockage, parse_net,
 *        parse_specialnet, parse_ndr, ignore_phy, ignore_filler,
 *        component_sink, net_sink, puts, cancel, heartbeat_cb, heartbeat_seconds)
 */
static PyObject *py_parse_chunks(PyObject *self, PyObject *args) {
    PyObject *chunks_obj;
    int skip_comp, parse_pin, parse_blockage, parse_net, parse_specialnet, parse_ndr;
    int ignore_phy, ignore_filler;
    PyObject *component_sink, *net_sink, *puts, *cancel, *heartbeat_cb;
    double heartbeat_seconds;
    int lines_mode = 0;
    if (!PyArg_ParseTuple(args, "OppppppppOOOOOd|p",
                          &chunks_obj, &skip_comp, &parse_pin, &parse_blockage,
                          &parse_net, &parse_specialnet, &parse_ndr,
                          &ignore_phy, &ignore_filler,
                          &component_sink, &net_sink, &puts, &cancel,
                          &heartbeat_cb, &heartbeat_seconds, &lines_mode))
        return NULL;
    PyObject *chunk_iter = NULL;
    if (lines_mode) {
        if (!PyList_Check(chunks_obj) && !PyTuple_Check(chunks_obj)) {
            PyErr_SetString(PyExc_TypeError,
                            "lines mode expects a list or tuple of str lines");
            return NULL;
        }
    } else {
        chunk_iter = PyObject_GetIter(chunks_obj);
        if (!chunk_iter) return NULL;
    }
    Ctx c;
    memset(&c, 0, sizeof(c));
    c.chunk_iter = chunk_iter;
    if (lines_mode) {
        c.lines_mode = 1;
        c.line_seq = Py_NewRef(chunks_obj);
        c.line_total = PyList_Check(chunks_obj)
            ? PyList_GET_SIZE(chunks_obj) : PyTuple_GET_SIZE(chunks_obj);
    }
    c.db_unit = 2000;
    c.declared_nets = -1;
    c.declared_special_nets = -1;
    c.skip_comp = skip_comp;
    c.parse_pin = parse_pin;
    c.parse_blockage = parse_blockage;
    c.parse_net = parse_net;
    c.parse_specialnet = parse_specialnet;
    c.parse_ndr = parse_ndr;
    c.ignore_phy = ignore_phy;
    c.ignore_filler = ignore_filler;
    c.component_sink = component_sink ? component_sink : Py_None;
    c.net_sink = net_sink ? net_sink : Py_None;
    c.puts = puts ? puts : Py_None;
    c.cancel = cancel ? cancel : Py_None;
    c.heartbeat_cb = heartbeat_cb ? heartbeat_cb : Py_None;
    c.heartbeat_seconds = heartbeat_seconds;
    c.reported_at = now_seconds();
    c.width = 0; c.height = 0;
    c.components = PyDict_New();
    c.nets = PyDict_New();
    c.pins = PyDict_New();
    c.ndrs = PyDict_New();
    c.blockages = PyList_New(0);
    c.tracks = PyList_New(0);
    c.die_area = PyList_New(0);
    c.shape = PyList_New(0);
    c.layers_used = PySet_New(NULL);
    c.design_name = PyUnicode_FromString("");
    if (!c.components || !c.nets || !c.pins || !c.ndrs || !c.blockages ||
        !c.tracks || !c.die_area || !c.shape || !c.layers_used || !c.design_name)
        goto fail;
    tokvec_init(&c.tok);

    /* Section order from DefParser.__parsingStart */
    enum { S_DESIGN, S_UNITS, S_PROPERTY, S_DIEAREA, S_TRACKS, S_NDR,
           S_COMPONENTS, S_PINS, S_BLOCKAGES, S_SPECIALNETS, S_NETS, S_COUNT };
    static const char *SEC_NAMES[S_COUNT] = {
        "DESIGN", "UNITS", "PROPERTYDEFINITIONS", "DIEAREA", "TRACKS",
        "NONDEFAULTRULES", "COMPONENTS", "PINS", "BLOCKAGES",
        "SPECIALNETS", "NETS"
    };
    int enabled[S_COUNT];
    memset(enabled, 0, sizeof(enabled));
    enabled[S_DESIGN] = enabled[S_UNITS] = enabled[S_PROPERTY] = enabled[S_DIEAREA] = 1;
    enabled[S_TRACKS] = 1;
    if (parse_ndr) enabled[S_NDR] = 1;
    enabled[S_COMPONENTS] = 1;
    if (parse_pin) enabled[S_PINS] = 1;
    if (parse_blockage) enabled[S_BLOCKAGES] = 1;
    if (parse_specialnet) enabled[S_SPECIALNETS] = 1;
    if (parse_net) enabled[S_NETS] = 1;
    if (skip_comp) {
        int later = parse_pin || parse_blockage || parse_specialnet || parse_net;
        if (!later) enabled[S_COMPONENTS] = 0;
    }
    int last_sec = -1;
    for (int i = 0; i < S_COUNT; i++) if (enabled[i]) last_sec = i;

    Line line;
    if (read_line(&c, &line) < 0) goto fail;
    while (line.n > 0 && !contains_end_design(line.p, line.n)) {
        int matched = 0;
        for (int sec = 0; sec < S_COUNT; sec++) {
            if (!enabled[sec]) continue;
            if (line.n >= strlen(SEC_NAMES[sec]) &&
                memcmp(line.p, SEC_NAMES[sec], strlen(SEC_NAMES[sec])) == 0) {
                matched = 1;
                switch (sec) {
                    case S_DESIGN: if (parse_design_line(&c, line) < 0) goto fail; break;
                    case S_UNITS: if (parse_units_line(&c, line) < 0) goto fail; break;
                    case S_PROPERTY: if (skip_property_section(&c, line) < 0) goto fail; break;
                    case S_DIEAREA: if (parse_diearea_line(&c, line) < 0) goto fail; break;
                    case S_TRACKS: if (parse_tracks_line(&c, line) < 0) goto fail; break;
                    case S_NDR: if (extract_ndr(&c, line) < 0) goto fail; break;
                    case S_COMPONENTS: if (extract_components(&c, line) < 0) goto fail; break;
                    case S_PINS: if (extract_pins(&c, line) < 0) goto fail; break;
                    case S_BLOCKAGES: if (extract_blockages(&c, line) < 0) goto fail; break;
                    case S_SPECIALNETS: if (parse_net_section(&c, line, 1) < 0) goto fail; break;
                    case S_NETS: if (parse_net_section(&c, line, 0) < 0) goto fail; break;
                }
                if (sec == last_sec) {
                    c.ended_at_last_type = 1;
                    goto done;
                }
                break;
            }
        }
        (void)matched;
        if (read_line(&c, &line) < 0) goto fail;
    }

done:
    c.section_id = 0;
    {
        PyObject *res = PyDict_New();
        PyObject *stats = PyDict_New();
        if (!res || !stats) { Py_XDECREF(res); Py_XDECREF(stats); goto fail; }
        if (dict_set_steal(stats, "forms", PyLong_FromLongLong(c.n_forms)) < 0 ||
            dict_set_steal(stats, "points", PyLong_FromLongLong(c.n_points)) < 0 ||
            dict_set_steal(stats, "lines", PyLong_FromLongLong(c.line_count)) < 0 ||
            dict_set_steal(stats, "statement_lines_max", PyLong_FromLongLong(c.statement_lines_max)) < 0 ||
            dict_set_steal(stats, "statement_chars_max", PyLong_FromLongLong(c.statement_chars_max)) < 0 ||
            dict_set_steal(stats, "points_max", PyLong_FromLongLong(c.points_max)) < 0 ||
            dict_set_steal(stats, "virtual", PyLong_FromLongLong(c.n_virtual)) < 0 ||
            dict_set_steal(stats, "rects", PyLong_FromLongLong(c.n_rects)) < 0 ||
            PyDict_SetItemString(stats, "layers_used", c.layers_used) < 0 ||
            PyDict_SetItemString(res, "stats", stats) < 0) {
            Py_DECREF(stats); Py_DECREF(res); goto fail;
        }
        Py_DECREF(stats);
        int rc = 0;
        rc |= PyDict_SetItemString(res, "design_name", c.design_name);
        rc |= dict_set_steal(res, "db_unit", mk_int(c.db_unit));
        rc |= PyDict_SetItemString(res, "components", c.components);
        rc |= PyDict_SetItemString(res, "nets", c.nets);
        rc |= PyDict_SetItemString(res, "pins", c.pins);
        rc |= PyDict_SetItemString(res, "ndrs", c.ndrs);
        rc |= PyDict_SetItemString(res, "blockages", c.blockages);
        rc |= PyDict_SetItemString(res, "tracks", c.tracks);
        rc |= PyDict_SetItemString(res, "die_area", c.die_area);
        rc |= PyDict_SetItemString(res, "shape", c.shape);
        rc |= dict_set_steal(res, "width", mk_int(c.width));
        rc |= dict_set_steal(res, "height", mk_int(c.height));
        rc |= dict_set_steal(res, "line_count", PyLong_FromLongLong(c.line_count));
        rc |= dict_set_steal(res, "n_nets", PyLong_FromLongLong(c.n_nets));
        rc |= dict_set_steal(res, "n_special_nets", PyLong_FromLongLong(c.n_special_nets));
        rc |= dict_set_steal(res, "declared_nets",
            c.declared_nets >= 0 ? PyLong_FromLongLong(c.declared_nets) : Py_NewRef(Py_None));
        rc |= dict_set_steal(res, "declared_special_nets",
            c.declared_special_nets >= 0 ? PyLong_FromLongLong(c.declared_special_nets) : Py_NewRef(Py_None));
        rc |= dict_set_steal(res, "ended_at_last_type", PyBool_FromLong(c.ended_at_last_type));
        if (rc != 0) { Py_DECREF(res); goto fail; }
        Py_CLEAR(c.chunk_iter); Py_CLEAR(c.line_seq);
        buf_free(&c.inbuf); buf_free(&c.linebuf);
        Py_DECREF(c.components); Py_DECREF(c.nets); Py_DECREF(c.pins); Py_DECREF(c.ndrs);
        Py_DECREF(c.blockages); Py_DECREF(c.tracks); Py_DECREF(c.die_area);
        Py_DECREF(c.shape); Py_DECREF(c.layers_used); Py_DECREF(c.design_name);
        tokvec_free(&c.tok);
        return res;
    }

fail:
    Py_CLEAR(c.chunk_iter); Py_CLEAR(c.line_seq);
    buf_free(&c.inbuf); buf_free(&c.linebuf);
    Py_XDECREF(c.components); Py_XDECREF(c.nets); Py_XDECREF(c.pins); Py_XDECREF(c.ndrs);
    Py_XDECREF(c.blockages); Py_XDECREF(c.tracks); Py_XDECREF(c.die_area);
    Py_XDECREF(c.shape); Py_XDECREF(c.layers_used); Py_XDECREF(c.design_name);
    tokvec_free(&c.tok);
    return NULL;
}

static PyMethodDef Methods[] = {
    {"parse_chunks", py_parse_chunks, METH_VARARGS, "streaming C DEF parse"},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef Module = {
    PyModuleDef_HEAD_INIT, "_def_parser_c", NULL, -1, Methods
};

static PyObject *load_class(const char *mod, const char *name) {
    PyObject *m = PyImport_ImportModule(mod);
    if (!m) return NULL;
    PyObject *c = PyObject_GetAttrString(m, name);
    Py_DECREF(m);
    return c;
}

PyMODINIT_FUNC PyInit__def_parser_c(void) {
    PyObject *m = PyModule_Create(&Module);
    if (!m) return NULL;
    UnsupportedException = PyErr_NewException("_def_parser_c.UnsupportedDef", NULL, NULL);
    if (!UnsupportedException) { Py_DECREF(m); return NULL; }
    Py_INCREF(UnsupportedException);
    PyModule_AddObject(m, "UnsupportedDef", UnsupportedException);
#define LOAD(mod, name, var) do { var = load_class(mod, name); if (!var) { Py_DECREF(m); return NULL; } } while (0)
    LOAD("vlsi_viewer.parsers.DEF.defComponent", "DefComponent", Class_DefComponent);
    LOAD("vlsi_viewer.parsers.DEF.defPin", "DefPin", Class_DefPin);
    LOAD("vlsi_viewer.parsers.DEF.defBlockage", "DefBlockage", Class_DefBlockage);
    LOAD("vlsi_viewer.parsers.DEF.defTrack", "DefTrack", Class_DefTrack);
    LOAD("vlsi_viewer.parsers.DEF.defNdr", "DefNdrRule", Class_DefNdrRule);
    LOAD("vlsi_viewer.parsers.DEF.defNdr", "DefNdrLayer", Class_DefNdrLayer);
    LOAD("vlsi_viewer.parsers.DEF.defNet", "DefNet", Class_DefNet);
    LOAD("vlsi_viewer.parsers.DEF.defWire", "DefWire", Class_DefWire);
    LOAD("vlsi_viewer.parsers.DEF.defSWire", "DefSWire", Class_DefSWire);
    LOAD("vlsi_viewer.parsers.DEF.defSPolygon", "DefSPolygon", Class_DefSPolygon);
#undef LOAD
    Str_default = PyUnicode_FromString("default");
    Str_PATH = PyUnicode_FromString("PATH");
    Str_RECT = PyUnicode_FromString("RECT");
    Str_POLYGON = PyUnicode_FromString("POLYGON");
    if (!Str_default || !Str_PATH || !Str_RECT || !Str_POLYGON) { Py_DECREF(m); return NULL; }
    if (PyModule_AddStringConstant(m, "protocol_version", "2") < 0) {
        Py_DECREF(m); return NULL;
    }
    return m;
}
