# Layout map: grey cells, arrow-key pan, right-drag zoom

Status: implemented 2026-12-12.

Follow-up to the layout map / hierarchy highlight work.

## Changes

1. **Grey standard-cell default.** `layout_map.SHADOW_RGB` changes from the ICC2-inspired
   lavender `#B39DDB` to a cool grey `#A0A8B0`, keeping highlighted hierarchies distinct.
   `SHADOW_ARGB` is derived from it, so the silhouette, tests and docs follow one constant.
2. **Arrow-key panning.** `GenericGraphicsView.keyPressEvent` handles Left/Right/Up/Down by
   translating the view range by 10% of its width/height. Arrow keys reach it only while the
   map has focus; the tree keeps its own arrow navigation. `F` (fit) and scene key forwarding
   are unchanged.
3. **Right-drag box zoom.** `GenericGraphicsView.mouseReleaseEvent` already computed the
   scene rectangle from a right-button drag but never applied it. It now calls
   `setRange(scene_rect, padding=0)` when the drag exceeds 3 screen pixels; a plain right-click
   is ignored. While dragging, a dashed cyan `QGraphicsRectItem` with a light cyan fill at
   z=1000 shows the zoom target; it is removed on release. This works in every mode that uses
   the graphics view (physical and metal).

## Tests

- `tests/test_layout_map.py`: the packed ARGB constant is the grey value.
- `tests/test_gui_smoke.py`: arrow keys move the view range in all four directions; a
  right-drag shrinks the range to the dragged box; a right-click without a drag leaves it alone;
  the layout dehighlight colour assertion follows `SHADOW_RGB` instead of a literal.

## As built (2026-12-12)

- `SHADOW_RGB = (0xA0, 0xA8, 0xB0)` → `SHADOW_ARGB = 0xFFA0A8B0`; `ui_highlight.py`'s palette
  comment and the README wording follow.
- `GenericGraphicsView.keyPressEvent` pans by 10% of the current range per arrow key;
  Up moves the scene content up and Down moves it down (the initial camera-up mapping was
  swapped at the user's request); `mouseReleaseEvent` applies the previously computed
  right-drag rectangle with zero padding.
- The right-drag target is drawn as a dashed cyan cosmetic-pen rectangle with a light cyan
  fill at z=1000 while dragging, and removed on release.
- Added two tests (arrow directions; right-drag zoom, visible box, and click no-op); full suite
  **893 passed**.
- `docs/physical.png` regenerated with the grey silhouette. `docs/metal.png` changed only from
  unrelated capture drift and was reverted.
