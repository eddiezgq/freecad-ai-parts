---
title: WenQuest MBD User Guide
subtitle: First edition
lang: en-US
---

# What WenQuest MBD is

WenQuest MBD is mechanism motion and dynamics software that runs inside FreeCAD. Give it an assembly (a FreeCAD assembly or a STEP file) and it computes:

- how every part moves (position, velocity, acceleration), with an animation in FreeCAD;
- the torque or force each drive needs, for example the torque a motor must deliver;
- the force on every joint (pins, slides), for sizing bearings and checking pins;
- natural frequencies and mode shapes of the mechanism;
- deformation and stress of flexible parts, large deflection and buckling of slender rods.

Three principles run through everything:

1. **Compute straight from the assembly.** The program finds the joints from the geometry (coaxial shafts and holes, mating guide faces) and states the geometric evidence for each one; AI only helps select them, and you confirm.
2. **Every run is checked.** Constraint residual, degrees of freedom, energy conservation and stability of a linearization are each reported as pass / fail / not judged; failures are reported as they are.
3. **The program fills in the numbers.** Every number in a report traces back to the results; AI-written explanations may only cite numbers the program gives.

The accuracy is documented in the WenQuest MBD Verification Manual installed with the software: 44 benchmark problems with 74 compared values (simple pendulum, Andrews squeezing mechanism, slider-crank, Hertz impact, gear backlash, rotor whirl, elastica, buckling load and more), all within the stated tolerances.

# Installing and uninstalling

- System: Windows 10 / 11, 64-bit.
- Run `WenQuest-MBD-Setup-<version>.exe` and follow the prompts. FreeCAD 1.0.2, CalculiX, Gmsh and the Python components are included; nothing else to install.
- The Start menu gets WenQuest MBD, the user guide, the verification manual (Chinese and English), getting-started examples and the license notices. The first start opens the WenQuest MBD workbench.
- To uninstall, use Windows Settings > Apps > WenQuest MBD. Your models, results and license file are not in the installation folder and are kept.
- PDF reports need LibreOffice (free); without it you get the Word report only.

# Free and Pro

| Feature | Free | Pro |
| --- | :---: | :---: |
| Kinematics, statics and dynamics of rigid parts (up to 15 parts) | ✓ | ✓ |
| Joints drafted from the geometry; revolute, translational, cylindrical, spherical, universal, fixed | ✓ | ✓ |
| Constant-speed and displacement-function drives | ✓ | ✓ |
| Spring-dampers, torsion springs, bushings, constant and function forces | ✓ | ✓ |
| Curves, animation, trust checks | ✓ | ✓ |
| Unlimited number of parts | | ✓ |
| AI joint selection | | ✓ |
| Flexible parts: modal beams, solids (stress contours), large-deformation beams | | ✓ |
| Contact, friction, clearance, gear mesh, beam elements, field elements, actuators | | ✓ |
| Machinery: motors, bearings (life), belts, chains, cables | | ✓ |
| Controllers: PID, state space, FMU co-simulation | | ✓ |
| HHT implicit integration; linearization and modes | | ✓ |
| Formal reports (Word / PDF, review checklist, traceability, AI explanation) | | ✓ |
| Draft a model from one sentence (AI drafts, a person confirms) | | ✓ |

When the free edition meets a Pro feature, it says which one and how to unlock it; it never produces partial results. The license only decides which features you can use; it never changes a result or a check.

# Where the commands are

The toolbar and the menu of the WenQuest MBD workbench:

- **Assembly multibody dynamics**: opens the calculation window (docked on the right);
- **License…**: shows whether you have Free or Pro, the activation code of this computer, and imports a license file;
- **Set AI key…**;
- **About WenQuest MBD**.

Build assemblies with FreeCAD's own Assembly workbench, or import a STEP file and let the program draft the joints. The interface language follows FreeCAD (Edit > Preferences > General > Language).

# Step 1: the assembly

Box 1 of the window offers three ways to start:

1. **Use the assembly in the current document**: an assembly built with the Assembly workbench (the `.FCStd` files of examples 1 and 2 are such assemblies).
2. **Import STEP and draft joints…**: the program reads the STEP file, finds candidate joints in the geometry and lists them:
   - a coaxial outer cylinder and hole: revolute (alternative: cylindrical);
   - a concentric ball and socket: spherical;
   - two or more pairs of mating planes with different normals: translational, along the only direction left free;
   - two or more shaft-hole fits on different axes: fixed.
   The evidence column says why. Untick the wrong ones, switch the type among the alternatives, choose the ground part (the one that does not move; by default the largest) and click "Confirm and build the assembly".
   With "Draft with AI" ticked (Pro), the AI only picks among these candidates, names them, chooses the ground part and gives reasons; it cannot invent joints or change their position or axis, and it says "please check" when unsure.
3. **Open model file…**: a JSON model in the `mbd-model/1` format (see "Model files"). Features without a control in the window, such as controllers, contact and large-deformation beams, are written in the model file.

![Importing STEP; AI selects the joints](img/en-step.png)

Every part needs a material (part property ShapeMaterial, from the FreeCAD material library); mass, center of mass and inertia come from its density and the geometry. If a material is missing the window lists exactly what is missing; densities are never guessed. Click "Pick materials for parts…" to set steel, aluminium, copper or plastic per part or for all at once, or type a density.

# Step 2: drives and analysis

1. **Drives**: in the table, give a joint "constant speed" (rpm for revolute, mm/s for translational), "displacement function" (degrees for revolute, mm for translational, `time` in s, 0 at t = 0),
   "velocity function" (°/s or mm/s, integrated to displacement), "acceleration function" (°/s² or mm/s², integrated twice; initial velocity in "Function…", default 0), or "load" (torque N·m or force N along the axis), or "no drive, initial speed" (free motion with a starting speed in °/s or mm/s).
   Example: `60*(time - sin(2*pi*time)/(2*pi))` turns from 0 to 60° in 1 s with zero velocity and acceleration at both ends (cycloidal motion). The same motion written as displacement, velocity or acceleration gives results that agree to 1e-6.
   Select a row and click "Function…" for the function editor (templates, check, curve preview). For a switch use `IF(x, if negative, if zero, if positive)` (the Adams form `IF(x: …)` also works); for example `IF(time - 0.5, 100, 100, 0)` is 100 before 0.5 s and 0 after. Revolute and translational joints can get friction in the "Friction / clearance" column ("Friction…": static / dynamic coefficients, pin radius, preload and so on, defaults as in Adams; a revolute joint can instead get radial clearance with "Clearance…": the pin rattles in the hole and contact force starts once the clearance is used up — clearance or friction, not both);
   the results include a friction-torque curve.
2. **Adding joints, force elements and measures**: pick a point in the 3D view (a vertex or a marker), then click the button. Added items go into the "WenQuest Dynamics" group in the model tree and are saved with the file; double-click to edit, untick the "Active" property to disable. The group also has "Part" and "Joints" subgroups listing the parts and joints of the assembly ("→ name"; links, the originals stay where they are): click an entry to select it in the 3D view; double-click a part to zoom to it or a joint to open the joint editor; untick "Active" on a joint to deactivate it (the degrees of freedom change accordingly; like the Adams model tree).
   - Add joint…: universal, constant velocity (a CV joint: equal speeds even when the shafts are at an angle), planar, point-on-plane, point-on-line, parallel axes, perpendicular axes, orientation (the two parts always keep the same orientation; only the three translations are free);
   - Add spring…, Add torsion spring… (on a revolute joint, stiffness N·m/°), Add bushing… (stiffness, damping and preload in six directions), Add field… (6×6 stiffness and damping matrices, directions may be coupled), Add beam… (an elastic beam between two points; pick material and section, the moments of inertia are computed; after a run the beam is coloured by stress, blue 0 → red maximum, and the result notes give the maximum normal stress and where it occurs);
   - Add force…, Add torque…: magnitude can be a function; "Direction rotates with" is ground (fixed direction), the loaded part, or another part (for example a radial force on a slider riding on a turntable);
   - Add measure… (distance between two points), Add contact… (solid contact between two parts), Add controller… (PID, state space or FMU: reads joint angles, speeds and so on and drives a torque or force on a joint); Add motor… (a motor on a revolute joint following its torque–speed characteristic: for a DC motor enter stall torque and no-load speed, T = stall torque × (throttle − speed / no-load speed); a servo motor can be picked from the parts library and gives at most its peak torque up to the maximum speed; or enter your own torque–speed points; an optional reduction ratio and efficiency give joint torque = ratio × efficiency × motor torque. A controller can drive the motor as an actuator, with commands clipped to the characteristic. Curves of motor speed, torque and power are produced. As in Adams Machinery motors); Add bearing… (rolling bearing, as in Adams Machinery bearings. Two mountings: with no vertex picked it sits on a revolute joint, adds no compliance and computes life from that joint's reaction and speed; with a vertex on the shaft picked first it is an elastic support — choose the housing (ground by default) and the axis; radial force F = k·δⁿ (n = 1.5 for ball-bearing Hertz contact), linear axial stiffness, and a tilt stiffness when a single bearing supports a shaft. C and C0 can come from a real bearing in the parts library (e.g. NSK 6000). Life per ISO 281: L10 = (C/P)ᵖ × 10⁶ revolutions, p = 3 for ball and 10/3 for roller bearings, varying loads averaged by revolutions; the result notes give L10 in revolutions and hours. A deep-groove bearing with axial load needs C0 and f0 to look up e, X, Y; if missing, the life is not judged and nothing is estimated; no fatigue life when the shaft does not turn); Add belt… (two pulleys, each on a revolute joint with the same support and parallel axes, as in Adams Machinery belts. Enter both radii, the stiffness of each span, the initial tension F0, the friction coefficient μ (equivalent value for V-belts) and damping; crossed belts are optional. Both sides carry tension only; when tight minus slack exceeds the Euler slip limit 2F0(e^{μθ}−1)/(e^{μθ}+1) (θ wrap angle on the small pulley) the belt slips, and the result notes say from when; the force pulling the shafts together goes into the bearing reactions. Curves show tight- and slack-side tension and the effective difference. With belts, chains or cables the integrator defaults to HHT. Do not add a belt to two pulleys that already have a FreeCAD belt joint); Add chain… (roller chain between two sprockets, each on a revolute joint, as in Adams Machinery chains. Enter both tooth counts, the pitch (12.7 mm for 08A), the stiffness of each span, initial tension (may be 0) and damping. Sprockets are regular polygons with pitch radius R = p / (2 sin(π/z)); with the driver at constant speed the chain speed v = ωR·cos φ varies periodically with fluctuation 1 − cos(π/z) (polygon effect), and the driven sprocket speed follows; both spans carry tension only and do not slip. Curves show tight-side tension and chain speed); Add cable… (as in Adams Machinery cables and pulleys. Pick two or more vertices in order in the 3D view: the cable runs from the first point through the middle points to the last; middle points act as pulleys (frictionless, radius ignored) and take the resultant of both sides; enter axial stiffness EA, free length (empty = current total length) and damping. Tension = EA × (total length − free length) / free length, zero when slack, and the result notes say from when it goes slack. With two falls holding a weight each fall carries W/2 and the static stretch is W·L0/(4EA));
   - Import curve…: reads a two-column table (CSV, x then y, header allowed; joined by cubic spline, Akima or straight lines) into the file; in drive and force functions write `SPLINE(name, time)` (for example a measured force–time curve) or `SPLINE(name, measure)`.
3. **Analysis**:
   - kinematic: with given drives, positions, velocities, the drive torques and the joint reactions (the drives must use up all degrees of freedom);
   - dynamic: free motion under gravity and force elements, or partly driven;
   - static equilibrium; static then dynamic;
   - linearization (modes); static then linearization (Pro).
   - simulation script (like an Adams simulation script, ADR-0220): one row per step in the "Steps" table — static equilibrium, kinematic (first step only), dynamic (to an end time); before a step you can change one parameter (e.g. a spring stiffness), and from a step on you can deactivate a drive; each step continues from the positions and velocities where the previous one ended, and the curves are joined in time. Example: static first, then dynamics with the spring four times stiffer: the block oscillates about the new equilibrium with period 2π√(m/4k).
4. **Integrator**: "automatic" by default: DOP853 (explicit, high order) for ordinary mechanisms, HHT (implicit) when there are flexible parts or beam elements. The status line says which one was used and why.
   Under "Solver settings" you can also set the relative and absolute error and the maximum step (like Adams HMAX); with HHT you can set α (−1/3 to 0, default −0.1, like ALPHA of Adams HHT): 0 adds no dissipation and conserves energy, more negative damps high-frequency vibration more. A negative α stays second-order accurate for fast-spinning parts with unequal principal moments of inertia (slender shafts, crankshafts with counterweights) (ADR-0238: the lockstitch start-up agrees with DOP853 within 0.01 %). Adams GSTIFF / WSTIFF are variable-order BDF, which corresponds to BDF here.
5. **Flexible parts** (Pro): choose a material in the "flexible" column and the part is reduced to a flexible solid (Gmsh mesh, CalculiX modes, with stresses), which takes tens of seconds to a few minutes. During integration the mass matrix is evaluated from precomputed modal invariants, so the work per step does not depend on the number of mesh nodes (ADR-0242: the lockstitch upper shaft with 37,000 nodes takes about 0.05 s per step, speed-up plus one revolution about 1.5 minutes). For a slender straight rod of constant section, choose "large-deformation beam: material"; the program measures the beam axis and section and computes large deflection, buckling and spin stiffening.
   The "Damping ratio" column of the flexible-parts table is the modal damping ratio of a flexible solid, from measurements or a handbook; left empty it is 0, so elastic vibration excited by start-up or speed changes never decays and stays mixed into the steady-state stresses. If, at the end, the stress vibration near a natural frequency of the whole system exceeds 5 % of the mean, a message names the frequency and its share, and says it may be resonance when it is close to a multiple of a drive speed (ADR-0250); start up more slowly, avoid that speed, or fill in the "Damping ratio" column (not used for large-deformation beams).
6. Click **Verify model** (optional, like Adams Model Verify): without solving, it lists the degrees of freedom (from the joints, the Gruebler count, the number of motions and how many remain), which joints the redundant constraints involve, parts not connected to ground by any joint, parts with wrong mass or inertia, and locking (more motions than degrees of freedom). Click an entry to select the parts or joints it concerns in the model tree. Example: a planar four-bar with four revolute joints has 1 degree of freedom and 3 redundant constraints (normal for a planar mechanism in space; they are removed automatically when solving).
   **Parameter study…** (like Adams Insight): pick design variables from the model (spring stiffness, part mass, drive speed, forces, position coordinates…, with lower and upper bounds, levels, optionally log-spaced); pick metrics from the curves of the last result as max, min, peak absolute, RMS, mean, final value, or the n-th natural frequency from a linearization. Three methods: sweep (equal steps per variable), design of experiments (Latin hypercube), optimization (SLSQP or Nelder–Mead, with an objective and constraints). Every evaluation is a full simulation; the best run is highlighted in yellow and the metric is plotted against the variable; settings and results are saved with the document. Example: a steel block on a spring, "smallest stiffness with frequency at least 10 Hz" gives k = m(2π·10)². Design variables can also be dimensions (length, distance, angle properties) and positions of the assembly's parts ("CAD part … · dimension / position"): each evaluation changes the CAD, recomputes mass and inertia and re-reads the assembly; the CAD is restored afterwards (ADR-0219, like Adams parametrics). Example: a pendulum rod of length 100, 200, 400 mm, frequency √(m·g·L/2 / J)/2π.
7. Click **Compute**. It runs in the background; FreeCAD stays responsive. While it runs, the parts move in the 3D view to the computed positions, the selected curves grow point by point, and contact points with their force arrows are drawn as they appear (like watching an Adams run); you can pause, resume or stop (the part already computed is kept as a result).

# Step 3: results

- **Errors and dead points**: when the analysis fails (locked mechanism, cannot assemble, integration failure part way, friction self-locking) or a kinematic run passes a dead point, a list opens with the time of each entry. Click an entry to select the joints and parts involved in the model tree (parts turn red until the list is closed) and move the animation to that moment. After a failure part way, the results up to that moment are given as usual and the check "the analysis reached the requested time" fails.
- **Trust checks**: constraint residual, degrees of freedom, energy conservation (without dissipation), work–energy balance (with drives or external forces: change in kinetic energy = work of external forces and drives), stability (for linearization), each pass / fail / not judged.
  "Not judged" does not mean failed: the item cannot be checked for this model. For example, with friction or with coupler efficiency losses the program does not compute the work lost separately, so the work–energy balance is "not judged", with the reason in brackets. With HHT the work is summed over every integration step, so few output points are fine; a negative α is judged too and the energy removed by numerical damping is reported separately (ADR-0243).
- **Curves**: drive torques, joint reaction forces and moments, part positions, measures, contact forces, kinetic energy; pick from the list. Tick more in the list below to see them together (same unit in one plot, different units stacked). "New page" adds a curve page with its own selection (switch with the tabs); "New window" opens another curve window with its own curves, whose time line follows the animation. Pages and open windows are saved with the document and restored when it is reopened (like the pages and windows of Adams PostProcessor).
- **Mode table**: natural frequencies and damping ratios after a linearization. Click a mode and the parts swing in the 3D view along that mode shape (like Adams mode-shape animation); "Mode amplitude" is how many mm or ° the largest component swings; "Stop mode animation" returns to the working point. Example: two equal masses between two walls on three equal springs: in mode 1 they swing together (ω = √(k/m)), in mode 2 against each other (ω = √(3k/m)).
- **Animation**: drag the slider or press Play; flexible parts are drawn as meshes colored by von Mises stress (blue low, red high). Tick "Reaction arrows": joint reaction forces are drawn as red arrows and reaction torques as purple double-headed arrows (right-hand rule: thumb along the arrow, fingers curl in the turning direction), scaled to the largest value over the run and moving with the animation. Reset puts the parts back.

![Results of the slider-crank](img/en-results.png)

# Reports (Pro)

Click **Write report…** and choose a folder. You get:

- the formal report `report.docx` (plus `report.pdf` with LibreOffice installed), in eight sections: summary, model (object counts, part mass and inertia, joints, force elements), trust checks, results (measure statistics: max, min, RMS, time of peak; curves; three animation snapshots), AI explanation, limitations, review checklist, traceability; with prepared / reviewed / approved boxes for signatures;
- `model.json`, `result.json`, the source ledger `report.ledger.json` and the revision record `report.record.json`.

The report language follows the interface language. Chinese and English reports have exactly the same numbers and the same result fingerprint. With "Draft with AI" ticked, the AI writes the explanation paragraphs. When it says *why* (in which phase a peak occurs, its sign, whether it comes mainly from gravity or inertia, which joint carries the largest force, whether the model includes friction, and so on), it may only repeat the reasons the program has worked out — the program re-runs the prescribed motion with gravity set to zero to split gravity from inertia, and values that are only numerical noise are left out of comparisons. The program fills in every number: a paragraph that states its own numbers or judgements such as "safe" or "acceptable" is rejected, and the report says so. The header reads "Draft, to be reviewed by an engineer".

Sample reports are in the three example folders (`sample-report.zh.pdf`, `sample-report.en.pdf`).

# Model files

Everything the window can do can be written in a model file, and features without a control in the window (controllers, contact, gears, beam elements, large-deformation beams, measures) are written there; then use "Open model file…" to compute, view results and write reports. The format is JSON `mbd-model/1`:

| Content | Field |
| --- | --- |
| Bodies | `bodies`: mass, center of mass and inertia for rigid bodies; `flex` for flexible ones (modal beam, solid, large-deformation beam) |
| Joints | `joints`: fixed, revolute, translational, cylindrical, spherical, universal, screw; point-on-plane, point-on-line, planar, parallel axes, perpendicular axes, orientation, constant velocity; optional friction, clearance on revolute joints |
| Couplers | `couplers`: fixed ratios for gears, belts, chains, optionally with efficiency (see "Transmissions") |
| Drives | `motions`: constant speed, displacement, velocity or acceleration function (`kind`), or load |
| Force elements | `forces`: forces and torques, spring-dampers, torsion springs, bushings, field elements, beams, gear mesh, actuators; machinery motors, bearings, belts, chains, cables |
| Contact | `geometries`, `contacts` |
| Control | `controllers`: PID, state space, FMU |
| Analysis | `analysis`: type, duration, output steps, integrator, `load_steps` (load stepping for large-deformation statics) |

The `pushrod-*.json` files of example 3 are model files you can adapt. When a model file is opened, the window takes the analysis type, duration, output steps and integrator from the file; change them to compute differently.

![Opening a model file: modes of the pushrod](img/en-file.png)

# Transmissions: gears, belts, lead screws, worms

When two joints move in a fixed ratio, you do not need tooth geometry: add one line to `couplers` in the model file:

```json
{"id": "g1", "joint_i": "R1", "joint_j": "R2", "ratio": -2, "efficiency": 0.97}
```

- `ratio`: driven joint angle ÷ driving joint angle (°/°); negative for external gears that reverse the direction. Translational joints count in mm; a rack and pinion is mm/°.
- `efficiency`: forward efficiency (driving side drives the driven side), between 0 and 1. **Write a decimal, not a percentage** — 97 is rejected ("97 is greater than the maximum of 1"). Omit it for a lossless coupler.
- `efficiency_back`: back-drive efficiency (the load drives the driving side back); it may be below 0, and **≤ 0 means self-locking** — the load cannot move it. If omitted it equals `efficiency`; giving it without `efficiency` is rejected.
- For lead screws use a **screw joint** (`type: "screw"`, `lead_mm`, positive for right-hand). With `thread_friction` (friction coefficient, thread angle, pitch diameter) the program computes forward and back-drive efficiencies from the inclined-plane formula; back-drive ≤ 0 is again self-locking.

After a run the status area has one line per coupler, e.g. "Coupler w: forward efficiency 0.479, back-drive efficiency -0.0635 — self-locking (the load cannot back-drive it)".

FreeCAD gear joints in an assembly (fixed-axis trains): the mesh force is added to the bearing reactions of both shafts — tangential force = torque ÷ pitch radius, radial force = tangential force × tan(pressure angle), pushing the gears apart. Enter the pressure angle in the "Pressure angle °" column of the transmission table; empty means the standard 20° for spur gears, and it is saved in the file. The curves include each mesh's tangential and radial force.

**Gear mesh stiffness** (as in Adams Machinery gears): click the last column "Mesh" of the transmission table to replace the rigid ratio with an elastic mesh force along the line of action. Enter the module (pitch radii must be whole multiples of half the module; the dialog shows the resulting tooth counts), choose "Constant" (mean mesh stiffness) or "Time-varying" (single-pair stiffness alternating between one and two tooth pairs, which excites mesh vibration at teeth × speed / 60), then damping and backlash. If the stiffness is unknown, enter the face width and click "Estimate per ISO 6336": single pair k₁ = 14 N/(mm·μm) × face width, mean k = k₁(0.75ε + 0.25); the source is written into the model file. The curves then include "Gear … mesh normal force" and "transmission error". Under a static load the driven gear turns Δθ = T / (k·r_b²) (r_b base radius). Only external gears with fixed axes qualify; with mesh stiffness set, leave efficiency empty. "Back to rigid ratio" removes it.

FreeCAD rack-and-pinion joints (RackPinion) in an assembly become couplers automatically: the pinion must be carried by exactly one revolute joint and the rack by exactly one slider; put the rack-side joint frame on the rack pitch line and enter the pitch radius as the distance. Which way the rack moves follows from rolling without slip (rack speed = angular speed × pitch radius, direction set by which side of the pinion the rack is on), not from which part was picked first.

**Planetary trains** (ADR-0208): a coupler links the two joints' own angles; a planet sits on a turning carrier, so the mesh condition must be written relative to the carrier, which adds the carrier's revolute joint as a third term:

```json
{"id": "gs", "joint_i": "S", "joint_j": "P1", "ratio": -1, "joint_k": "C", "ratio_k": 1}
```

This means Δq_P1 = −1 × Δq_S + 1 × Δq_C (sun and planet of equal radius). `joint_k` and `ratio_k` go together; a coupler with a third term cannot have an efficiency (planetary losses come later).

In a FreeCAD assembly, draw it as usual: the sun and the carrier each on a revolute joint to the frame, each planet on a revolute joint to the carrier; a "Gears" joint between sun and planet and a "Belt" joint between ring and planet (internal meshes turn the same way); the ring grounded or fixed to the frame. On import the program finds the carrier joint itself and writes the third term. The mesh point follows the planet every frame; the mesh forces go into the sun and planet bearings, and the planet bearing forces pass through the carrier to the carrier joint. With several identical planets a rigid model cannot decide how they share the load; the program splits it equally and says so in the status area.

Benchmark (`tests/test_mbd_assembly.py`, `tests/test_mbd_planetary.py`): 20-tooth sun input, fixed 60-tooth ring, carrier output, 3 planets: ratio 4; 4 N·m on the carrier needs 1 N·m on the sun; each planet bearing carries 2 T_s ÷ (3 r_s) = 66.67 N (r_s = 10 mm).

| Example (measured, WenQuest CAD 0.7) | Result |
| --- | --- |
| Two gear stages, efficiency 0.97 each | Input drive torque 60 N·m lossless, 63.77 N·m with losses = 60 ÷ (0.97 × 0.97) |
| Worm 1:30, forward 0.649, back-drive 0.465, 5 N·m load on the wheel | Not self-locking: after 0.5 s the wheel has turned back 167.69°, the same as the analytical solution |
| Same worm, forward 0.479, back-drive −0.0635 | Self-locking: the wheel does not move (0°) |

For self-locking the program uses friction that can truly stick (like `stick_slip` in the next section), which the HHT integrator does not support yet: with the integrator on "Auto" the program uses DOP853 instead and says so; if the model file asks for HHT explicitly the run is refused with the reason — use DOP853 or Radau.

# Options for friction, cams and controllers

| To do | In the model file | When |
| --- | --- | --- |
| Friction that truly sticks | `law: "stick_slip"` in a joint's `friction` | Things that must hold still: brakes, self-locking, parking on a slope. The default smooth friction is zero at zero speed and creeps slowly |
| Guide and bearing length | `guide_length_mm` / `pin_length_mm` in `friction` | A side moment can jam a guide (drawer effect): normal force = lateral force + 2 × moment ÷ length |
| Gear mesh stiffness that varies along the mesh | `single_tooth_stiffness_n_per_mm` on a gear mesh (optionally `contact_ratio`) | Transmission-error ripple and mesh excitation; the stiffness must come from ISO 6336 or FEA — the program does not guess it |
| Cams | a `geometries` entry with `type: "cam"` (law: cycloidal, modified trapezoid, 3-4-5 polynomial, harmonic; base radius, lift …) and a `contacts` entry to the follower roller | Profile generated from the motion law; whether the follower lifts off and at what speed it starts to jump |
| Digital controllers | `sample_time_s`, `delay_steps`, `actuator_lag_s` on a controller | Real controllers compute in steps and have delays; without them the report notes "computation delay not modelled" |

# Draft a model from one sentence (Pro)

If you cannot write a model file and have no assembly, describe the mechanism in a sentence; the AI drafts the model and a person confirms it before anything is computed. Three templates are available: **slider-crank, four-bar linkage, double pendulum**.

1. Click **Draft from a sentence…** and write the mechanism, the lengths, the section and density (or masses), the speed and direction of rotation, the direction of gravity and how long to compute. **For now the sentence must be written in Chinese**: the checks look for Chinese words such as 曲柄滑块 (slider-crank), 四杆 (four-bar), 双摆 (double pendulum), 顺时针 / 逆时针 (clockwise / counter-clockwise). Example:
   “曲柄滑块：曲柄长 30 mm，连杆长 120 mm，杆宽 10 mm、厚 6 mm，铝合金，密度 2700 kg/m³；滑块 0.5 kg，沿 x 方向滑动，与曲柄轴共线。y 轴向上，重力竖直向下。曲柄顺时针匀速 1200 rpm。算 0.1 s。”
   (Slider-crank: crank 30 mm, connecting rod 120 mm, bars 10 mm wide and 6 mm thick, aluminium, density 2700 kg/m³; slider 0.5 kg sliding along x, in line with the crank axis. y is up, gravity points down. The crank turns clockwise at a constant 1200 rpm. Compute 0.1 s.)
2. The AI only fills the template's parameters, and **every number must quote the words it came from**. The program checks each one: is the quote really in the sentence, does the unit match, is the direction (clockwise / counter-clockwise, gravity) right, is there a parameter the sentence never mentioned, can the mechanism be assembled?
   - Parameters that pass are built into the model; the others are listed under "not used" with the reason;
   - Anything the sentence does not say (e.g. the direction of rotation) the AI may not guess: it becomes a **question**;
   - A mechanism with no template (e.g. a cam) or a four-bar whose lengths cannot close is reported, not drafted.
3. After reading the sources and the questions, click **Confirm draft…** and enter who confirms. If questions remain you are first asked whether they have all been dealt with; answering "No" builds nothing.
4. The confirmed model goes into the window: change the analysis settings, compute and write a report as usual. **The model records its source**: the sentence, the AI model, which parameter quoted which words, who confirmed it and when.

The slider-crank drafted from the sentence above: crank mass 0.00486 kg (= 2700 × 0.030 × 0.010 × 0.006), slider stroke 60 mm (= 2 × 30), and 0.1 s is exactly two revolutions.
It needs an AI service key (**Set AI key…**); without one the window asks you to enter it first.

# License

1. Menu **WenQuest MBD > License…** shows whether you have Free or Pro and the activation code of this computer.
2. After buying Pro, send us the activation code; when you receive the license file (`.json`), click **Import license file…**.
3. The license is checked offline. When it expires you are back on Free; your models, results and reports are unaffected. One license file can enable both WenQuest FEA and WenQuest MBD.

![License window](img/en-license.png)

# AI key and data

- AI joint selection and AI explanations need an AI service key: DeepSeek in China, Claude elsewhere, switching to the other on errors. Enter it under **Set AI key…**.
- The key is stored only in your user folder, not in the installation folder.
- Only part names, volumes and the candidate joints found by the program, or a summary of the results, are sent to the AI, **never the model files**. Assemblies and results stay on your computer.

# Getting-started examples

Three examples are in the `examples` folder of the installation (Start menu: Getting-started examples):

1. **Slider-crank (Free)**: import `slider-crank.step`; the program drafts three revolute joints and one translational joint; steel; crank at 1200 rpm; kinematics give the crank drive torque and the reaction at every pin.
2. **Two-joint arm (Pro)**: import `arm.step`; the AI picks the shoulder and elbow joints; the shoulder turns 60° and the elbow −90° in 1 s; the two joint motor torques (peaks 1.79 N·m and 0.25 N·m); Chinese and English reports.
3. **Slender pushrod buckling (Pro, model files)**: a pinned-pinned steel rod φ20 × 1000 mm under different compressive loads, static then linearization; the square of the first bending frequency falls linearly with the load, and its zero gives the buckling load, about 0.4 % from Euler's formula.

Each folder has a description (`README.md`), a results summary (`results.json`) and sample reports in Chinese and English.

There is also a **whole-machine case** (repository `examples/wenquest-mbd/06-lockstitch`): the WQ-LS lockstitch machine with upper shaft, needle bar, take-up, rotary hook, timing belt, two 6201 bearings and a servo motor, solved rigid and with a flexible upper shaft; more than ten results are checked one by one against independent hand calculations (needle displacement within 1e-11 mm, start-up time within 0.02 %, bearing loads within about 1 % RMS), and the problems found during validation are recorded.

# FAQ

**"Cannot compute yet: … material".** Give every part a material (part property ShapeMaterial), then click "Use the assembly in the current document" again.

**"This is a WenQuest MBD Pro feature".** The free edition lists the Pro features in use. Remove them or import a Pro license.

**"Kinematic analysis needs 0 degrees of freedom (… DOF remain after adding drives)".** Kinematics need drives that use up all degrees of freedom; use dynamics, or drive the remaining joints.

**Constraint residual "fail".** Usually joint axes that are not parallel or positions that are off (an over-constrained spatial loop); check the assembly, or change a revolute joint to a spherical or cylindrical one.

**Slow computation.** Stiff systems with flexible parts or beam elements use the HHT integrator ("automatic" picks it); very many output steps also slow things down.

**Only Word, no PDF.** Install LibreOffice and write the report again.

# Verification and support

- The WenQuest MBD Verification Manual (Chinese and English) is in the Start menu. Every number in it was computed by running the tests of that version of the software.
- Results must be reviewed by a qualified engineer before use.
