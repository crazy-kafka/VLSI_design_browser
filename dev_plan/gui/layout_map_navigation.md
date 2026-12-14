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

## Hit-test performance fix (2026-12-14)

On a real 2600×1800 design (~10M instances) the right-drag zoom box appeared with a short lag.
Root cause: `GenericGraphicsView` forwarded every press/move/release to the `QGraphicsScene`, which
hit-tests scene items. The layout `QGraphicsPixmapItem` used its default `MaskShape` (cost scales
with the ~90M-pixel mask), and the macro `QGraphicsPathItem` tests its whole path (~29 ms for 17k
rects even with `acceptedMouseButtons = NoButton`). The box was created/updated after that dispatch.

Measured (offscreen): `scene.items()` on a 2500×1650 mask took 27 ms with `MaskShape` vs ~0 ms with
`BoundingRectShape`; a 17k-rect path took ~29 ms; a heavy-scene `GenericGraphicsView` press is now
~0.2 ms.

Fix:
- `LayoutView` sets `_pix_item.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)`.
- `GenericGraphicsView` treats the scene as display-only: mouse press/move/release, wheel, double-click
  and context-menu events are handled without forwarding to the scene; `mousePressEvent` sets focus
  and accepts the event. The zoom box is created on press and updated on move directly.
- Added tests for the pixmap shape mode and for mouse events not reaching scene items; full suite
  922 passed.
