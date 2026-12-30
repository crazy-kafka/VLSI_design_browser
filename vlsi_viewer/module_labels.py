"""Short names for highlighted hierarchy modules in the Layout map.

Pure string logic so the naming rules (duplicate leaves, long paths, elision and
ambiguity suppression) can be tested without Qt.
"""
from collections import defaultdict

ELLIPSIS = "…"
DEFAULT_MAX_CHARS = 28


def _segments(path):
    return [part for part in str(path or "").strip().split("/") if part]


def _middle_elide(text, limit):
    """Keep a non-empty head and tail of ``text`` within ``limit`` characters."""
    text = str(text)
    limit = max(1, int(limit))
    if len(text) <= limit:
        return text
    if limit == 1:
        return text[:1]
    if limit == 2:
        return text[0] + ELLIPSIS
    keep = limit - len(ELLIPSIS)
    head = (keep + 1) // 2
    tail = keep - head
    if tail <= 0:
        return text[:keep] + ELLIPSIS
    return text[:head] + ELLIPSIS + text[-tail:]


def _fit_suffix(segments, limit):
    """Fit a suffix (root-to-leaf segments) into ``limit`` characters."""
    limit = max(1, int(limit))
    full = "/".join(segments)
    if len(full) <= limit:
        return full
    leaf = segments[-1]
    if len(segments) == 1:
        return _middle_elide(leaf, limit)
    context = f"{segments[0]}/{ELLIPSIS}/{leaf}"
    if len(context) <= limit:
        return context
    if len(leaf) <= limit:
        return leaf
    return _middle_elide(leaf, limit)


def module_labels(paths, max_chars=DEFAULT_MAX_CHARS):
    """Map full hierarchy paths to short, unambiguous display labels.

    ``paths`` may be unsorted/duplicated; entries without any segment are ignored.
    ``max_chars`` is either one global character budget or a mapping path -> budget
    (the UI derives it from each module's available screen width).

    Each path starts from its shortest suffix of path segments that no other active
    path shares (a unique leaf, otherwise growing toward the root). If it is too
    long, the earliest context segment and the leaf are kept with ``…``; if only the
    leaf fits it is used alone; an oversized leaf is middle-elided. Labels that
    still collide after shortening are given one more parent segment, and are
    omitted when no budget-fitting unambiguous label exists.
    """
    unique = []
    seen = set()
    for path in paths:
        segs = _segments(path)
        key = "/".join(segs)
        if not segs or key in seen:
            continue
        seen.add(key)
        unique.append((key, segs))
    if not unique:
        return {}

    def budget(path):
        if isinstance(max_chars, dict):
            return max(1, int(max_chars.get(path, DEFAULT_MAX_CHARS)))
        return max(1, int(max_chars))

    suffix_len = {}
    for key, segs in unique:
        k = 1
        others = [other for other_key, other in unique if other_key != key]
        while k < len(segs):
            tail = segs[-k:]
            if not any(len(other) >= k and other[-k:] == tail for other in others):
                break
            k += 1
        suffix_len[key] = min(k, len(segs))

    segs_by_path = dict(unique)
    suppressed = set()
    exhausted_labels = set()
    labels = {}
    for _ in range(max(len(segs) for _k, segs in unique) + 1):
        labels = {}
        for key, segs in unique:
            if key in suppressed:
                continue
            k = suffix_len[key]
            labels[key] = _fit_suffix(segs[-k:], budget(key))
        # A label that forced another path to be suppressed stays ambiguous;
        # a surviving path must grow away from it or be suppressed as well.
        for key, label in list(labels.items()):
            if label in exhausted_labels:
                suppressed.add(key)
                del labels[key]
        groups = defaultdict(list)
        for key, label in labels.items():
            groups[label].append(key)
        collisions = [keys for keys in groups.values() if len(keys) > 1]
        if not collisions:
            break
        grew = False
        for keys in collisions:
            for key in keys:
                if suffix_len[key] < len(segs_by_path[key]):
                    suffix_len[key] += 1
                    grew = True
                elif len(keys) > 1:
                    suppressed.add(key)
                    exhausted_labels.add(labels[key])
        if not grew:
            # Full paths still truncate to the same text under a tiny budget.
            for keys in collisions:
                for key in keys:
                    suppressed.add(key)
            labels = {k: v for k, v in labels.items() if k not in suppressed}
            break
    return {key: label for key, label in labels.items() if key not in suppressed}
