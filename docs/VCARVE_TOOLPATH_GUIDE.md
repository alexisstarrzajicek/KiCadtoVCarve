# Vectric VCarve Layer-to-Toolpath Template Guide (`0.80 mm` Bit Workflow)

This guide walks through setting up a reusable **Vectric VCarve Toolpath Template (`.toolpaths`)** once so that every DXF exported by **KiCad to VCarve** turns into complete CNC G-code in **one click (`Recalculate All Toolpaths`)**.

---

## 1. Exported DXF Layer Reference

Every `*_vcarve.dxf` file uses deterministic semantic layer names and explicit `$INSUNITS` (`mm` or `in`), anchored by default with `(0, 0)` at the **Bottom-Left corner of `BOARD_OUTLINE`**:

| DXF Layer Name | DXF Color | Entity Type | Recommended VCarve Toolpath |
| :--- | :--- | :--- | :--- |
| `COPPER_TRACES` | Red | Closed `LWPOLYLINE` | **2D Profile (Outside / Right)** for trace isolation, *or* combine with `COPPER_POCKET_BOUNDARY` for **Pocket** rubout |
| `COPPER_POCKET_BOUNDARY` *(optional)* | Orange | Closed `LWPOLYLINE` | **Pocket** (select both `COPPER_TRACES` + `COPPER_POCKET_BOUNDARY` to clear all unused copper) |
| `DRILL_0.80mm`, `DRILL_1.00mm`, `DRILL_3.20mm`, … | Cyan | True `CIRCLE` | **Drilling Toolpath** (drills exact center of every circle on that layer) |
| `MILL_SLOTS` | Magenta | Closed `LWPOLYLINE` | **2D Profile (Inside / Left)** or **Pocket** through full PCB thickness |
| `BOARD_OUTLINE` | White / Black | Closed `LWPOLYLINE` | **2D Profile (Outside / Right)** through full PCB thickness + **Holding Tabs** |
| `ALIGNMENT_PINS` *(optional)* | Green | True `CIRCLE` | Drill the two outside-board fixture holes for repeatable double-sided registration |
| `LASER_COPPER_KEEP` *(optional)* | Yellow | Closed `LWPOLYLINE` | Fiber-laser copper-keep boundary geometry, expanded by half the measured kerf |
| `LASER_BOARD_CUT` *(optional)* | Blue | Closed `LWPOLYLINE` | Fiber-laser board perimeter path, compensated outward by half the kerf |
| `LASER_INTERNAL_CUT` *(optional)* | Teal | Closed `LWPOLYLINE` | Fiber-laser slot and cutout paths, compensated inward by half the kerf |
| `LASER_DRILLS` *(optional)* | Magenta | True `CIRCLE` | Fiber-laser hole paths with diameters reduced by the measured kerf |

### Optional Double-Sided Registration Holes

Enable **Generate two registration holes below the board** to add the `ALIGNMENT_PINS`
layer without changing the existing milling layers. The default holes are 3.175 mm
diameter, centered 5 mm below the board's lower Edge.Cuts edge, and spaced 25 mm
center-to-center. Use the same dimensions and fixture coordinates for both copper-side
exports. Confirm that your spoilboard or fixture has material beyond that edge before
cutting the holes.

### Optional Fiber-Laser Compensation

Enable **Generate separate fiber-laser compensated layers** to add the four `LASER_*`
layers. The default kerf is 0.15 mm; replace it with a measured value for the material,
focus, and laser setup. Compensation uses half the kerf: retained copper regions grow,
the outer board perimeter moves outward, and internal openings and drill circles shrink.
The normal `COPPER_TRACES`, `BOARD_OUTLINE`, `MILL_SLOTS`, and `DRILL_*` milling geometry
is left unchanged.

These are vector boundaries only. They do not encode laser power, speed, hatch/fill
strategy, or machine-specific toolpaths. In particular, `LASER_COPPER_KEEP` describes
the compensated copper to preserve; configure the laser CAM process to remove copper
outside those regions and verify the resulting isolation clearances before running a job.

---

## 2. VCarve Job Setup (Single-Sided FR-4 / FR-1 Copper Clad)

1. Open **Vectric VCarve** (Desktop or Pro) and click **Create a new file** (or **File → Import → Import Vectors…** on an existing job).
2. Recommended **Job Setup**:
   * **Job Type:** Single Sided
   * **Job Size (X, Y):** slightly larger than your PCB stock (e.g., `+5 mm` margin)
   * **Material Thickness (Z):** `1.60 mm` (standard 1.6 mm PCB blank)
   * **Z Zero Position:** **Material Surface** (crucial for consistent copper isolation depth — use a Z-probe touch plate directly on the copper surface!)
   * **XY Datum Position:** **Bottom Left Corner `(0, 0)`** (matches the plugin's default CNC origin)
   * **Units:** `mm`
3. Import `<board>_vcarve.dxf` via **File → Import → Import Vectors…**.
   * *Tip:* When exporting `B.Cu` (Bottom Copper) for through-hole components, keep **Mirror Horizontally** checked in KiCad so your bottom traces match the physical copper side facing up on the CNC spoilboard.

---

## 3. Building Your 1-Click VCarve Toolpath Template (`.toolpaths`)

VCarve's **Vector Selector (`Selector...` button at the bottom of each toolpath)** lets a toolpath automatically select vectors by **Layer Name** instead of manual mouse clicks.

### Toolpath 1 — Copper Isolation (`01_Copper_Isolation`)
* **Toolpath Type:** **2D Profile Toolpath**
* **Cut Depth (`C`):** `0.08 mm` – `0.12 mm` (`1 oz/ft²` copper is `0.035 mm` thick; `0.10 mm` cleanly clears fiberglass variations without excessive bit load)
* **Tool:**
  * **Default:** `0.80 mm` End Mill, *or*
  * **30° / 45° Angled Engraving V-Bit:** Select **30° Angled V-Bit** or **45° Angled V-Bit** in the KiCad export dialog (enter your bit's flat tip width, e.g. `0.10 mm`, and cut depth, e.g. `0.10 mm`). The plugin computes the exact copper-surface cut width ($W = d_{\text{tip}} + 2 \cdot z \cdot \tan(\theta/2)$: `0.154 mm` for `30°` or `0.183 mm` for `45°`) for DFM clearance checks. Define a matching **Engraving** tool (side angle = `15°` for `30°` included, or `22.5°` for `45°` included, with `0.10 mm` flat diameter) in VCarve's Tool Database so VCarve offsets by the exact kerf at `0.10 mm` depth!
* **Machine Vectors:** **Outside / Right**
  * *Why it works:* Because the plugin boolean-unions all connected pads, tracks, arcs, and zones into watertight outer contours (and inner zone holes), VCarve automatically cuts *outside* copper islands and *inside* ground-plane clearance holes without slicing across pad junctions!
* **Vector Selection (Automatic):**
  1. Click **Selector...** near the bottom of the Profile panel.
  2. Check **Closed Vectors** → **Only on Selected Layers** → check **`COPPER_TRACES`**.
  3. **Check `Associate with toolpath`** and click **Close**.
* Click **Calculate**.

*(Alternative: Full Copper Rubout Pocket)*
If you enabled **`Generate COPPER_POCKET_BOUNDARY layer`** (`-0.40 mm` default inset) in KiCad:
* Create a **Pocket Toolpath** (`0.10 mm` cut depth, `0.80 mm` End Mill, **Offset** strategy).
* In **Selector...**, check **Closed Vectors** on **both** `COPPER_TRACES` and `COPPER_POCKET_BOUNDARY`, check **`Associate with toolpath`**, and click **Calculate**. VCarve will mill away all unused copper between `COPPER_POCKET_BOUNDARY` and your `COPPER_TRACES` islands!

---

### Toolpath 2 — Through-Hole Drilling (`02_Drill_0.80mm`, `03_Drill_1.00mm`, …)
*(Tip: If you want to drill everything with your `0.80 mm` bit or minimize collet swaps, set **Drill Snap / Merge Tolerance** in KiCad, e.g., `0.20 mm` to merge `0.80 mm`–`1.00 mm` pads, or create one Drilling toolpath per standard bit size in your template: `0.80 mm`, `1.00 mm`, `3.20 mm`.)*

* **Toolpath Type:** **Drilling Toolpath**
* **Cut Depth (`C`):** `1.80 mm` (`1.60 mm` board + `0.20 mm` into spoilboard so holes punch cleanly through)
* **Tool:** Matching PCB carbide drill bit (e.g., `0.80 mm` Drill)
* **Peck Drilling:** Enable **Peck Drilling** (e.g., `0.60 mm` peck depth) to evacuate fiberglass dust and prevent snapping small carbide bits.
* **Vector Selection (Automatic):**
  1. Click **Selector...** → check **Circles** → **Only on Selected Layers** → check **`DRILL_0.80mm`**.
  2. **Check `Associate with toolpath`** and click **Close**.
* Repeat for any additional standard drill layers you keep in your kit (e.g., `DRILL_1.00mm`).

---

### Toolpath 3 — Internal Routed Slots (`04_Mill_Slots_0.8mm`)
* **Toolpath Type:** **2D Profile Toolpath** (or **Pocket Toolpath** for wide cutouts)
* **Cut Depth (`C`):** `1.75 mm` (through board thickness)
* **Tool:** `0.80 mm` End Mill (`0.40 mm`–`0.50 mm` pass depth)
* **Machine Vectors:** **Inside / Left**
* **Vector Selection (Automatic):**
  1. Click **Selector...** → **Closed Vectors** → layer **`MILL_SLOTS`**.
  2. **Check `Associate with toolpath`** and click **Close**.

---

### Toolpath 4 — Board Cutout (`05_Board_Outline_Cutout`)
* **Toolpath Type:** **2D Profile Toolpath**
* **Cut Depth (`C`):** `1.75 mm`
* **Tool:** `0.80 mm` (or `1.50 mm` / `1/16"`) End Mill
* **Machine Vectors:** **Outside / Right**
* **Add Tabs to Toolpath:** Check **Add tabs to toolpath** (`Length: 2.5 mm`, `Thickness: 0.6 mm`, `4 tabs` minimum) so the PCB doesn't break free on the final pass.
* **Vector Selection (Automatic):**
  1. Click **Selector...** → **Closed Vectors** → layer **`BOARD_OUTLINE`**.
  2. **Check `Associate with toolpath`** and click **Close**.

---

### Saving & Reusing the Template
1. Make sure all toolpaths you created have their visibility checkboxes checked in the **Toolpath List**.
2. Click the **Save All Visible Toolpaths as a Template** icon in VCarve's Toolpaths tab and save as `KiCad_PCB_0.8mm.toolpaths`.
3. **On every future PCB:**
   * Export `<new_board>_vcarve.dxf` from KiCad (making sure the **DFM Clearance Check** passes for `0.80 mm`!).
   * Import `<new_board>_vcarve.dxf` into VCarve.
   * Click **Load Toolpath Template**, pick `KiCad_PCB_0.8mm.toolpaths`, and click **Recalculate All Toolpaths**!
   * Preview all toolpaths in 3D and save G-code to your CNC controller.

---

## 4. Designing PCBs in KiCad for a `0.80 mm` Milling Bit

To pass the plugin's `0.80 mm` **Check Clearances (DFM)** check with zero copper bridges:
* **KiCad Net Class Clearance:** In KiCad **Board Setup → Design Rules → Net Classes**, set **Clearance = `0.85 mm`** (gives `0.05 mm` safety margin above your `0.80 mm` bit) and **Track Width = `0.80 mm` – `1.20 mm`**.
* **2.54 mm (`0.100"`) Pitch DIP ICs & Pin Headers:**
  * Standard `2.54 mm` pin pitch minus a `0.85 mm` clearance gap allows a maximum pad width of **`1.69 mm`**.
  * Use **`1.60 mm` circular or oval pads** (`2.54 - 1.60 = 0.94 mm` gap → **PASSES `0.80 mm` bit cleanly!**). Avoid `1.80 mm+` wide pads on `2.54 mm` headers (`2.54 - 1.80 = 0.74 mm` gap → flagged by the DFM checker because a `0.80 mm` bit cannot fit between the pins).
* **Internal Slots:** Keep oblong pad slots and internal `Edge.Cuts` cutouts **`>= 0.85 mm` wide**.
