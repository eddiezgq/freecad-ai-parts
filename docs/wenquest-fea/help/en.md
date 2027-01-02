---
title: WenQuest FEA User Guide
subtitle: Edition 1
lang: en-US
---

# What WenQuest FEA is

WenQuest FEA computes the strength, stiffness and natural frequencies of parts inside FreeCAD. The solver is CalculiX, the mesher is Gmsh, and pre- and post-processing use FreeCAD's FEM workbench. It adds three buttons to the FEM workbench:

- **Draft from one sentence (AI)**: describe the material, supports and loads in one sentence; AI drafts the constraints and loads, the program checks every item, and you confirm.
- **Compute and check**: every run includes a three-level mesh-convergence study, a reaction-balance check and a singularity check, and ends with an overall credibility verdict.
- **Report**: a Word / PDF report with a reviewer checklist and traceability data, in Chinese or English.

Three principles hold throughout:

1. **AI drafts; it never decides.** A study drafted by AI must be confirmed by an engineer before it can be solved. Every number in a report is filled in by the program; the AI-written "explanation and suggestions" may only quote numbers the program produced.
2. **Every run is checked.** Results that fail the checks get no safety factor, and the report says why.
3. **Data has sources.** Every value in the material library cites its source (GB/T, ASTM, handbooks); values without a source are not included.

Accuracy is documented in the *WenQuest FEA Verification Manual* installed with the software: 42 benchmark problems (cantilever, thick-walled cylinder, stress concentration at a hole, NAFEMS LE1 / LE10 / FV52, Euler column, Hertz contact, plasticity, large deformation, harmonic response and more), all within the stated tolerances.

# Installing and uninstalling

- System: Windows 10 / 11, 64-bit.
- Run `WenQuest-FEA-Setup-<version>.exe` and follow the prompts. The installer already contains FreeCAD 1.0.2, CalculiX, Gmsh and the Python components it needs; nothing else is required.
- The Start menu gets "WenQuest FEA", the verification manual (Chinese and English) and the license notices. On first start the program opens in the FEM workbench.
- To uninstall, use Windows Settings → Apps → WenQuest FEA. Your model files, results and license file are not in the installation folder and are kept.
- PDF reports need LibreOffice (free) on the computer; without it, reports are produced in Word format only.

# Free and Pro editions

| Feature | Free | Pro |
| --- | :---: | :---: |
| Static, modal and linear buckling analysis of a single solid part | ✓ | ✓ |
| Mesh-convergence, reaction-balance and singularity checks with a credibility verdict | ✓ | ✓ |
| Results in the FEM workbench (contour plots, deformation, clipping) | ✓ | ✓ |
| Thermal analysis, fatigue life | ✓ | ✓ |
| AI one-sentence drafting, AI explanation and suggestions | | ✓ |
| Formal report (Word / PDF, reviewer checklist, traceability) | | ✓ |
| Several parts: bonded, contact, bolt preload | | ✓ |
| Elastic-plastic material, large deformation | | ✓ |
| Harmonic response, random vibration, response spectrum, transient | | ✓ |
| Added mass, shells, beams, load combinations | | ✓ |
| Topology optimization | | ✓ |
| Large models over 200,000 elements | | ✓ |

When the free edition reaches a Pro feature, it says which feature and how to enable it; it never produces a partial result. The license only decides whether Pro features are available; it never changes any result or check verdict.

# Where the commands are

- **Solve menu and toolbar** (in the FEM workbench, before "Run solver calculations"): Draft from one sentence (AI), Geometry preparation, Analysis setup, Compute and check, Design variants, Topology optimization, Report, Result curves; the menu also has "Thermal · fatigue".
- **Help menu** (before "About FreeCAD"): WenQuest FEA: License…; WenQuest FEA: AI key…; About WenQuest FEA.

![The buttons in the FEM workbench](img/en-buttons.png)

The interface language follows FreeCAD (Edit → Preferences → General → Language). When you create a report you can choose its language separately, for example a Chinese interface with an English report.

# Way 1: build the analysis with the FEM tools (free edition)

For engineers who already use FreeCAD FEM. Getting-started example 1 (joint housing J2-HSG) follows these steps:

1. Open the part (File → Open, STEP or FreeCAD file) and switch to the FEM workbench.
2. Create an analysis container (Model → Analysis container) and add the CalculiX solver. Set the solver's analysis type to static, frequency (modal) or buckling.
3. Apply FEM's own constraints and loads to faces of the part: fixed, displacement, force, pressure and so on.
4. Click **Compute and check**. The first time, you choose a material from the material library (every value there cites its source, listed in the report; the FEM material card is not used).
5. The solve runs in the background and FreeCAD stays responsive. When it finishes you see the overall credibility verdict; results go into the analysis node, where FEM's result tools show contour plots, deformation and clipping.

![Choosing a library material](img/en-adopt.png)

To change the analysis type or use any of the following without AI, click **Analysis setup** (before "Compute and check"), fill in the panel and click "Apply".

- **Parts**: the analysis may reference several parts (for example two parts joined with FEM's "Tie"); for each part choose a library material and a material model: linear elastic, perfectly plastic (yield strength from the library), or an elastoplastic curve (true stress:plastic strain points, with a source).
- **Load cases and combinations**: create named load cases and assign each load to one; write combinations as "case=factor", with a source for the factors (standard and clause, or "user specified") — the program does not choose factors for you. Combinations are a Pro feature.
- **Steps**: static (optionally large deformation, or for one combination), modal, buckling, harmonic, random vibration, response spectrum, transient (mode superposition or full method, see "Dynamic step types" below). Write parameters as "name=value" separated by semicolons, e.g. for harmonic "Min frequency Hz=10; Max frequency Hz=2000; Damping ratio=0.02". Damping ratio, frequency range and times have no defaults; you fill them in.
- **Connections** (F4): spring, bushing, bearing, joint (fixed, revolute, cylindrical, translational, spherical). Click "Add connection" and choose the type; in the 3D view select one or more faces on one part and click "Selected faces → side A"; take side B the same way, or click "Side B to ground". Write parameters as "name=value", e.g. for a spring "direction=0, 0, 1; Stiffness N/mm=1000", for a bearing "Axis direction=1, 0, 0; Radial stiffness N/mm=50000; Axial fixed=yes". Stiffnesses have no defaults; a bearing without a radial stiffness is treated as ideally rigid (the report says so). A connection ties the overall motion of the two face groups without stiffening the faces; locked directions use a very large (penalty) stiffness, and the "Connection elements" check reports the residual relative motion.
- The panel says what is wrong (for example, an elastoplastic material cannot be used for a harmonic step) and leaves the analysis unchanged.

**Material library** (30 materials; the list is grouped: steel, stainless steel, cast iron, aluminum, titanium, plastics):

- Each material says whether its strength is a **guaranteed value** (the minimum a national standard specifies, e.g. GB/T 699, GB/T 9439) or a **typical value** (the average from a vendor datasheet or handbook; real parts may be lower). The trust notes in the result and report list the basis and sources of the materials used.
- Where a standard only gives a range (gray-iron modulus 103–118 GPa, for example), the lower bound is used: deflections come out larger, which is conservative.
- **Plastics**: values are vendor-datasheet typical values for test bars at 23 °C. Datasheets do not give Poisson's ratio, so it is taken from DuPont's design guide bands (lower modulus, larger ratio). Plastics creep and lose strength with temperature and moisture; the calculation is linear-elastic at room temperature, so parts under long-term load or heat need a separate check — the result says so. Nylon comes dry and conditioned (moisture-saturated, much lower modulus and strength); pick the one that matches the part's environment. Glass-filled nylon is treated as brittle (safety factor on breaking strength), and its modulus and strength are flow-direction values.
- If a material lacks a value (ABS has no thermal expansion coefficient, for example), any analysis that needs it is **unknown**; nothing is estimated.

When you add several filters to an FEM result pipeline — a probe (value at a point), a line (curve along a line), a clip — first set the pipeline's "Mode" property to "Parallel": in the default "Serial" mode each filter takes the previous filter's output, so a line added after a probe shows only zeros.

Harmonic and transient results are curves and do not go into FEM post-processing: after solving, click **Result curves** to see displacement amplitude and stress amplitude against frequency (peaks marked), or displacement against time for transient probes. The chart is also saved in the result folder.

For contact use FEM's own "Contact" constraint (one face on each side, friction coefficient optional). Bolted joints, temperatures and fatigue are added in **Analysis setup** (next three sections); elastic supports and so on still need drafting from one sentence (Pro).

After a run with contact, the analysis node holds an extra **contact results** pipeline; pick the field to display: contact status (0 open, 1 sticking / closed, 2 sliding), contact pressure, penetration, slip, shown on the slave faces. The properties of the static result object include the contact report (for each pair: the share of slave-face area that is open / sticking / sliding, max pressure, normal force, max penetration, max slip, max gap where open) and the connection forces (force, moment, relative translation and rotation of each connection, in its local axes). The report has the same "Contact and connections" section.

![Contact results: a block pressed onto a base and pushed sideways, contact pressure (high at the edges)](img/en-contact.png)

**Staged loading** (F24): with contact or bolts, clamping first and pushing first give different results.

1. In **Analysis settings**, split the loads into load cases (for example press and push).
2. In the "Staged loading" table, write one stage per row. A factor is **the total at the end of that stage**: "press=1, push=1.5" means the clamping load in full and the side load at 1.5 times; a load case that is not listed has been removed. If the model has a prescribed displacement, its factor goes in the last column; empty means 1.
3. Or write one sentence and click **Draft order (AI)** (Pro), for example "clamp first, then push sideways to 1.5 times, then release". The AI only fills the table, and every number must be found in your sentence. If a number is left over, or a load has no matching load case, the table is not filled and you are asked first.
4. Click "Apply", then "Compute and check". Each stage gets its own result and contact result. The message and the report say in which stage each contact pair starts to slide and in which stage the whole face slides.

Bolts are tightened to their preload before the first stage and then locked; to see the state right after tightening, add a row with empty factors. Staged loading works for linear elastic material, small deformation and tetrahedral meshes, without temperature loads, and not together with load combinations or fatigue. When it cannot be used the reason is given; the loads are never applied all at once instead.

**Contact solver**: a static step accepts "Contact solver=Automatic / Fast / general". Automatic uses the fast solver when it can and the general one (CalculiX) otherwise; the result says which was used and why. The fast solver handles contact between real parts at 300,000 nodes in a few minutes (7 minutes and 2.6 GB measured on a two-core computer).

**Shells and beams in the interface** (F5b):

- **Shells**: make a face in the Part workbench (a "Plane", or a mid-surface taken from a part). In FEM add "Shell plate thickness" (Model → Element geometry → Shell plate thickness), pick the face and enter the thickness. Put supports and loads on the face's **edges** or on the face (shells do not take vertices): a simple support is a "Displacement" constraint z = 0 on the edges, plus two edges holding the in-plane motion.
- Click **Analysis settings**: the "Type" column of the parts table shows "shell"; next to the mesh, "Shell element" can be quadratic triangles (S6, the default) or quadratic quadrilaterals (S8R, more accurate on regular plates). Steps can be static, modal or buckling.
- **Beams**: draw the beam axis in a sketch (or a Part line). In FEM add "Beam cross section" (Model → Element geometry → Beam cross section), pick the line, choose rectangle, circle or pipe and enter the sizes. Put supports and loads on the line's end points (vertices) or on the whole line (a force on the whole line is spread evenly along it).
- In the "Section" column of **Analysis settings**, add what FEM cannot express: a **rectangle** needs a direction, e.g. "direction=0,1,0" (the direction of the width, perpendicular to the beam axis); a **box** is "Box; Width=60; Height=40; Wall=3; direction=0,1,0" (same wall on all four sides; the rectangle outline in the FEM beam cross section can be anything). Circles and pipes need nothing. A direction almost parallel to the axis is refused before solving.
- After solving click **Shell and beam results**: shells have a "surface" choice (top, mid-surface, bottom) that shows that layer's maximum von Mises stress and where it is; beams have an "along the axis" page with axial force, two shears, torque and two bending moments against arc length. The section forces come from an independent Timoshenko beam program and are drawn only when it agrees with the CalculiX axis displacement within 1 %; otherwise the page says **unknown**, draws nothing and suggests a finer mesh (a short, stocky box beam can do this: CalculiX's box section is stiff in shear, 1.3 % off at L/h ≈ 12).

![Shell: choosing the surface](img/en-shell-surface.png)

![Beam: section forces along the axis](img/en-beam-axis.png)

**Where the bad elements are** (F5b): after solving, the Analysis gets a "bad elements" group of marker points — red for inverted or badly distorted elements, orange for elements whose edges were straightened after going quadratic (no group when there are none). Click **Mesh and bad elements**: the top shows the mesh (element count, mesh size, thinnest wall where it was refined, faces not refined by curvature, how many were straightened); below, each one is listed, and clicking a row selects that point and turns the view to it. The report's mesh section has the same list (first 5).

![Mesh and bad elements: straightened elements at the hole edge](img/en-mesh-bad.png)

**Bolted joints** (F11): the bolt is not modelled as a solid.

1. In the Analysis setup connection table click **Add connection** and choose the type **Bolt**.
2. Select faces and click **Selected faces** once for each side:
   - one side: the face under the bolt head (or nut), e.g. the cover's top face;
   - other side: the tapped-hole face.
3. Write the parameters as "name=value", e.g. "Size=M8; Property class=10.9; Tightening torque N·m=25; Torque coefficient K=0.2".
   - Size: the stress area is looked up in the Bossard coarse-thread table (M3–M24). For other sizes write "Stress area mm²=…".
   - Property class: sets which steel's elastic constants the bolt uses (class 8.8 uses quenched and tempered 45 steel; 10.9 and 12.9 use quenched and tempered 42CrMo). It also gives the proof stress for the strength check.
   - Preload: write "Preload N=…" directly, or a tightening torque plus a torque coefficient K. K varies a lot with lubrication and surface finish, so it has no default: you must enter it.
4. Add one row per bolt. Several bolt heads may share one end face: each bolt is coupled only to a ring of diameter 2d around its own hole axis (a plain washer), and the rings do not overlap.
5. Join the clamped parts with either **bonded** or **contact**:
   - bonded: they never separate, so you only get the bolt forces;
   - contact: loosening can also be judged. When the external load separates the parts, "bolt loosening" fails.

After the run, the static result object has a "Bolts" property: for each bolt the preload, working force, residual clamp force, and the loosening and strength verdicts. The strength check reports the equivalent stress as a percentage of the proof stress; it counts the whole tightening torque as thread torsion, which is conservative. The report has the same table.

**Section force probes**: in the probe table click **Add probe**, select a set of faces and click **Selected faces → probe**. The result gives the resultant force passing through those faces and the moment about their centroid, for comparison with hand calculations or tests.

**Temperatures** (F11): in the temperature table click **Add temperature** and choose a type:

- **Face temperature (°C)**: select faces and enter the temperature they are held at, e.g. motor end face 90 °C, far end 20 °C. The temperature everywhere else comes from one steady heat-conduction solve.
- **Uniform temperature change (K)**: select any face of the part and enter the rise (or drop) in K.
- **Temperature field from a thermal analysis**: enter the thermal result file (relative to the study file). Add "| step id" to pick a step.

The **reference temperature** is the stress-free temperature; leave it empty for 20 °C. Modulus and yield strength follow the temperature where the material library has a table (6061, 7075, 304, Q235, Q345 and 45 steel; sources in the report):

- each node uses its own temperature;
- temperatures outside the table are not extrapolated: the strength is **unknown** and no safety factor is given.

The result object's "Temperatures" property gives each part's temperature range and the safety factor based on strength at temperature.

**Fatigue** (F11): in the fatigue row choose how the load varies, then enter the required cycles, the surface factor and the size factor.

- How the load varies:
  - fully reversed (e.g. forward/reverse);
  - zero to maximum (pulsating, e.g. start-stop);
  - alternating between two load cases (enter two load case ids). Points whose principal directions change use the Findley critical-plane method.
- The surface and size factors come from tables for the surface finish and the size of the critical section. They are yours to set: the panel will not apply without them.

After the run, the Analysis node gets a "Fatigue life (lg cycles)" contour pipeline, and the static result object gets a "Fatigue" property with the worst point's life, the required cycles, and pass or fail. Notch support (the FKM relative stress gradient correction) is not applied in this version, so results are on the safe side; the report says so.

**Variable-amplitude loading** (F25): the loads on real parts usually vary. Define a load case, assign the loads to it, then choose "Follows load blocks or a history (variable amplitude)" in the fatigue row. There are three ways to fill it in:

- **Load blocks**: one level per row. The factors multiply the loads of the case: 1 is the load as defined, a negative number is the opposite direction. The cycles are per repeat, and "required cycles" is the number of repeats of the whole set. For example, let one repeat be one day: start-stop from 1 to 0, 20 cycles; overload from 1.5 to 0, 40 cycles; for 10 years enter 3650.
- **Import a history**: click "Import history (CSV)…". The first row holds the load case ids; each row below holds the factors at one moment. A column named time is ignored. Several load cases can each have a column and are combined in step.
- **One sentence** (Pro): for example "20 starts a day, each with two overloads to 1.5 times, for 10 years", then click **AI: build load blocks**. The AI only splits the sentence; the program reads the numbers, multiplies and converts them, and shows how below the table. If a count or the service life is missing, it asks you and leaves the table empty. The surface and size factors are still yours to enter.

Variable amplitude scales the stress by the factors, so it only works where stress is proportional to load. Studies with contact, preload, large deformation, rubber or creep are refused, with the reason. If the principal directions change with the load at highly stressed points, the conclusion is "unknown".

**Strain life**: use it when there is local plasticity at a notch and the life is short (tens to hundreds of thousands of cycles). The material needs cyclic data: the library has nine materials marked "NASA specimens", plus 6061-T6. For others you can tick "Estimate from tensile strength" (steel, aluminium and titanium alloys only); the life is then for reference and the conclusion is at most "unknown".

When reading the result:

- It is a **conservative screening**, not an exact prediction. Against published tests, most results for ordinary-strength steel are within a factor of 3; for high-strength steel the life may be underestimated 5 to 10 times, and more at sharp notches.
- Life means the appearance of a crack of about 1 to 2.5 mm, not fracture. To go on to fracture, use crack growth.
- The conclusion uses the conservative Neuber method. The report also lists the Glinka energy method; the two give the life range.
- A prediction beyond 100 million cycles is outside the range of the test data, so the conclusion is "unknown"; use the stress-life method instead.
- If a whole section yields, the method does not hold and the conclusion is "unknown"; use an elastic-plastic analysis. Yielding of a whole section in bending is not detected, so check the static assessment yourself.

**Dynamic step types** (F13): choose the type in the step table and write parameters as "name=value".

- **Prestressed modal**: write "Prestress=yes" for a modal step. A static solution under the loads comes first, then the natural frequencies in that loaded state.
  - For rotating parts add a centrifugal load; centrifugal stiffening and spin softening are included. Gyroscopic effects are not, so the result is not a rotor critical speed; use the "Rotor dynamics" step for that.
  - Assemblies with contact and bolts work too; contact is frozen in its state at the end of the static step. A contact pair that did not close gives **unknown**.
  - When the load exceeds the buckling load no frequency is given; the program says the structure is already unstable.
- **Response spectrum**: the maximum response under an earthquake or shock spectrum, e.g. "Spectrum table Hz:m/s²=1:5, 10:20, 33:8, 100:8; Damping ratio=0.05; direction=1, 0, 0 / 0, 0, 1 * 0.65".
  - Give one to three mutually perpendicular directions separated by "/", each with an optional "* factor".
  - Modes are combined by complete quadratic combination (CQC) by default; "Mode combination=SRSS" uses the square root of the sum of squares and warns about closely spaced modes.
  - Higher modes that were not extracted are added at the zero-period acceleration. If the last two points of the spectrum are not flat, give "Zero-period acceleration m/s²=…", otherwise the result is **unknown**.
  - If the first natural frequency is below the start of your spectrum, the step is refused; nothing is extrapolated.
- **Random vibration**: "direction=0, 0, 1; PSD table Hz:(m/s²)²/Hz=5:1, 2000:1; Damping ratio=0.02" gives RMS and three-sigma displacement and stress.
- **Transient (mode superposition)**: fast, linear models only.
- **Transient (full method)**: allows contact, plasticity and large deformation, e.g. "End time s=0.02; Output interval s=0.0002; Shortest period s=0.002; Amplitude time:factor=0:1, 1:1; Rayleigh damping ratio,f1,f2=0.02, 50, 500".
  - "Shortest period" is the shortest vibration period you care about; the maximum increment is 1/20 of it. You can also give "Maximum increment s=…" directly.
  - The run is repeated with half the increment; if the peaks differ by more than 5 % the result is **unknown**. "Increment check=no" skips this, but the verdict is then **unknown**.
  - **It is slow**: about 2.5 s per increment for 14,000 nodes, so 200 increments plus the check take about 25 minutes. After the first few increments the program estimates the total and asks if it exceeds 5 minutes. You can stop midway and still see what was computed.
  - It is not suited to high-speed impact or drop tests.

Then click **Result curves**: spectral acceleration per mode for a response spectrum; maximum displacement, maximum stress and the force of each contact pair against time for the full method. Values and checks are in the report.

![Full transient: maximum displacement and stress against time](img/en-direct-curves.png)

**Stress linearization** (F13, pressure vessels): splits the stress through the wall into membrane, bending and peak. Static steps and solids only.

1. In the "Stress linearization" table click **Add linearization**.
2. Click a point on the wall directly in the 3D view (selecting in the model tree carries no position), then click **Use picked point → linearization**. The program finds the opposite face through the wall.
3. Choose the stress category and enter the allowable stress S. Both are yours to decide under the code you use; without them only values are given and the verdict is **unknown**.

![Stress linearization: a point picked on the wall](img/en-linearize-panel.png)

After solving, the static result object has a "Linearized" property and the report has the same table; **Result curves** plots the stress through the wall with the linearized line. The verdict is **unknown** when there are fewer than three element layers through the wall, or when a line end is within two element sizes of a constrained face or a sharp internal corner. The rule is the common one in design by analysis; it was not checked against the text of a standard, so verify it against your code.

![Stress linearization: hoop stress through the wall](img/en-linearize-curves.png)

**Rubber (hyperelastic)** (F14): for parts that deform a lot, such as seals and rubber pads.

1. In the parts table set the material model to "Hyperelastic"; leave the material column empty.
2. With test data: click **Fit to test data**, paste two columns (stretch and nominal stress) from a table and click **Fit**. The program tries several models, lists the error and where each becomes unstable, and recommends one. Choose a row and click **Use the selected row**.
3. With known parameters: type them in the parameter column, for example "Name=NBR; Model=Mooney-Rivlin; C10 MPa=…; C01 MPa=…; Valid stretch range=0.7, 1.5".
4. The source is required. The program ships no default rubber parameters and does not guess them from hardness.

![Fitting rubber parameters to test data](img/en-rubber-fit.png)

What to know:

- With uniaxial tension data only, results under compression or biaxial loading have no basis and the verdict is **unknown**. For parts in compression use compression or equibiaxial data.
- Strains beyond the test data give **unknown**.
- With tetrahedra the reactions and deformation are reliable, but the hydrostatic pressure inside is not. Thin bonded rubber pads need a swept hexahedral mesh and a measured bulk modulus.
- No safety factor is given (rubber has no yield strength): read the largest stretch, the reactions and the contact pressure. A verdict on stretch needs an allowable value.
- Stress softening, stress relaxation, compression set and temperature are not included.

**Long-term loading (creep)** (F14): two ways.

- **Long-term modulus**: common for plastic parts, and fast. Set the material model to "Long-term modulus" and enter the isochronous stress-strain curve from the supplier's data sheet, for example "Curve time h=10000; Design life h=8000; Temperature ℃=23; Curve strain:stress MPa=0.005:9, 0.01:16". Keep the step static; the result is the deformation after that time under load.
- **Step-by-step creep**: set the material model to "Creep", add a "Creep" step and enter "Hold time h". It shows deformation, stress and relaxation over time, but it is slow: tens of seconds for a small model, possibly hours for a real part. Parameters can be fitted to creep curves (stress, time and creep strain in three columns, at least two stresses).

![Creep: displacement, stress and creep strain over time](img/en-creep-curves.png)

The verdict is **unknown** when stress or time goes beyond the test data, or when halving the time increment changes the result by more than 5 %. Creep can be combined with contact and bolts (see "Bolt preload relaxation" below), but not with spring-type connections or temperature loads, and rupture life is not computed.

**Automatic refinement by error** (F14): at the bottom of Analysis settings tick "Refine automatically by error" and enter the target error (5 % by default). The program solves a coarse mesh, estimates the error everywhere and refines only where it is large, until the target is met. It replaces the three-level mesh convergence check.

- An "error distribution" item appears in the model tree; show it to see where the error is large. **Result curves** plots the error against the number of nodes.
- At inner corners without a fillet and at point loads the error does not drop. The program lists these places; do not read stresses there.
- For linear static models with tetrahedra, without contact or bolts.

![Error distribution: the error is largest where it is red](img/en-error-map.png)

**Carbon fibre layups** (F15): extract the mid-surface of a thin part to get a shell, then set its material model to "Layup" in the parts table; no library material is needed.

1. In the parameters column write, for example, "Angles=0/45/-45/90; Ply thickness mm=0.183; Symmetric=yes; 0° direction=1, 0, 0; Carbon fibre library=8552-IM7". Angles go from the bottom ply to the top. For cylinders use "Point on cylinder axis mm", "Cylinder axis" and "Cylinder 0° along" (axial or hoop) instead.
2. For a material that is not in the library, enter E1, E2, ν12, G12 and the five strengths (Xt, Xc, Yt, Yc, S) yourself; the source is required.
3. After solving, the "FapPlies" property of the static result and the report list fibre, transverse and shear stress for every ply, and which ply fails first and how.

Keep in mind:

- The reserve factor is how many times the stresses can grow before failure; below 1 the ply has already failed. Hashin decides by default; Tsai–Wu and maximum stress are listed beside it.
- With mean strengths only, a part that does not fail is still **unknown**: about half the specimens fall below the mean. Use B-basis values or specified minimums.
- Only first-ply failure is judged. Delamination, interlaminar stress at holes and free edges, and impact damage are not covered.
- The two library materials have no density; for modal analysis or gravity enter the constants and density yourself.

**Orthotropic solids** (F15): for solids whose stiffness depends on direction (3D prints, rolled plate) choose "Orthotropic" and enter all nine elastic constants plus "Direction 1" and "Direction 2". This version gives stresses in the material directions and does not judge strength.

**Collapse with initial imperfection** (F15): thin or slender parts in compression often carry far less than the ideal value from "Buckling".

1. Add a "Collapse (with initial imperfection)" step and write "Imperfection mm=…; Basis of the amplitude=…". Take the amplitude from manufacturing or assembly tolerances or a measurement; there is no default.
2. The program computes linear buckling, adds the buckling shape to the part as an imperfection, loads it step by step, and repeats with half and twice the imperfection.
3. **Result curves** shows load factor against maximum displacement, and initial imperfection against capacity; factors refer to the working load.

Slender columns and flat plates keep carrying load after they buckle, so there is no highest load. The program then reports the factor at which displacement grows sharply. It is about 78 % of linear buckling whatever the imperfection. The maximum displacement for each imperfection is given as well: judge by the allowed deflection and stress.

If loading stops while the stiffness has not dropped, the solver did not converge: the verdict is **unknown**, never loss of stability. For complete cylinders in axial compression the NASA SP-8007 empirical knockdown is also given and the lower value is used. A buckling shape is only an estimate of the real imperfection; for critical parts use the measured shape or test.

**Cracks: will it break suddenly, and how many cycles remain** (F16): use these two steps when an inspection finds a crack, or to decide how often to inspect.

1. In the "Cracks" table click **Add crack**, click the position on the surface in the 3D view (an edge for a corner crack), then click **Selected point → crack**.
2. Enter the size, for example "Depth a mm=3; Half length c mm=4.5; Size basis=magnetic particle test". If the inspection found nothing, enter the smallest crack it can find. If no crack plane is given, it is set perpendicular to the largest tensile stress. A corner crack also needs "Depth direction".
3. **Fracture (will the crack break suddenly)**: write "Crack=k1; Required factor=1.5; Compute plastic limit=yes" in the step, and "Toughness MPa·√m=…; Toughness source=…" in the fracture properties. The result gives stress intensity factors, the failure assessment diagram and how many times the load can still grow. The plastic limit takes from a few minutes to twenty minutes.
4. **Crack growth (how many cycles remain)**: add "Growth library=…" to the fracture properties (click **Crack growth library…** for the list) and write "Crack=k1; Min/max load=0; Required cycles=100000; Inspection factor=3" in the step. Use 0 for zero to maximum and -1 for fully reversed loading. About ten crack sizes are solved.

When you read the result:

- **Fracture toughness has no default.** Published values for one grade can differ by a factor of two, so use a test value for your own material. Without it the verdict is **unknown**, and the program tells you the smallest toughness that would be safe.
- Growth data for steel is the upper bound of the scatter, so the life is conservative. Data for aluminium is a mean line: cracks in about half of the parts grow faster, and a life below twice the requirement is **unknown**.
- A crack pressed shut does not grow, and the program says so. A partly closed crack is **unknown**.
- When the crack is about to break through, or leaves the trusted range of the data, the life stops there and is not extrapolated.
- Welding residual stress, crack kinking, retardation after overloads, corrosion and cracks in shells are not covered.
- In a part under internal pressure the fluid enters the crack and pushes it open. This version does not include that, so the result is on the unsafe side: add extra margin.

**Rotor dynamics: at which speed does the shaft resonate** (F18): for spindles, pump shafts, fan shafts and other bodies of revolution. Every part in the analysis rotates.

1. In the "Connections" table add a **Bearing**, pick the journal face only and leave the other side empty (grounded), then write the axis direction and the radial stiffness in N/mm. For a shaft clamped at one end use a fixed constraint.
2. Add a **Rotor dynamics (critical speeds)** step and write "Point on axis mm=0,0,0; Axis direction=0,0,1; Maximum speed rpm=20000; Operating speed rpm=3000; Required separation (ratio)=0.2". You choose the last value; 20 % is common practice. Without it only the separation is reported, with no verdict.
3. For a disc, gear or coupling that is not modelled, add a row to the "Rotor" table, pick the face it sits on and enter its mass and both inertias.
4. If a bearing has different stiffness in two directions, damping or cross-coupled stiffness, add another row, pick the same journal face and enter kxx, kyy, cxx, cyy and their source.
5. To see how far the shaft whirls, add an "Unbalance" row.

Click **Result curves**: in the Campbell diagram, the dots where a frequency line meets the dotted "Frequency = speed" line are the critical speeds. Amplitude curves follow below.

When you read the result:

- **A natural frequency at rest is not a critical speed.** With a large disc the frequencies change as the shaft turns; the program includes the gyroscopic effect.
- Unbalance excites forward whirl. If the bearings are equally stiff in both directions it does not excite backward whirl, which is listed for reference only. Torsional and axial modes are listed separately and are not critical speeds.
- **Bearing stiffness has no default.** Without it the bearing is treated as fully rigid. The real critical speeds will be lower, so the verdict is **unknown**. A disc with mass but no inertia is also **unknown**.
- Without damping the amplitude is unbounded exactly at a critical speed, so the curve is broken there.
- With damping or cross-coupled stiffness the onset speed of instability is given: above it the whirl grows without any external force.
- Bodies of revolution only. Keyways and small holes matter little and are accepted; square shafts, crankshafts and two-pole motor rotors are **unknown**.
- Centrifugal stiffening, internal damping of the shaft, flexible foundations and run-up through resonance are not covered.

**Drop** (F20): what happens when a product falls off a table. Choose the step "Drop", add no supports or loads, and fill in:

- **Drop height mm** or **Impact speed m/s**, one of them only.
- **Down direction**: sets how the part lands. 0, 0, -1 means the present -z side faces down; to land on a corner, point the direction at that corner.
- **Friction coefficient** between part and floor. Required; write 0 for smooth.
- End time, output interval and maximum step may stay blank; the program sets them from the contact time of the impact.

The result gives the peak impact force, peak deceleration (multiples of g), contact time, stress, plastic strain left and rebound speed. "Result curve" shows the impact force over time, and "Deformation animation" plays the impact in true time order.

Five checks run automatically, and a failed one gives **unknown**: energy balance, impulse equal to momentum change, same result with half the step, run long enough to leave the floor, fine enough mesh at the landing spot.

Before you use it:

- The floor does not deform, which is on the safe side. A real floor deforms and lowers the force.
- If the stress is above yield, add plastic data and run again. Otherwise stress and force are both too high; the program reminds you.
- No fracture or break-up. Only the first impact is computed, not a second hit after tipping over.
- Do not let a flat face land perfectly square on the floor. That is an ideal case, and the force and deceleration come out unrealistically high (a small aluminium housing dropped from 1 m: 700,000 g landing flat, 1,300 g landing tilted). Tilt the down direction by a few degrees, for example 0.25, 0.15, -1.
- Landing on a sharp corner or a ball is slow: model the rounded edges of the real part. If the run is expected to take more than 5 minutes, you are asked first.
- Typical run time: about 20 minutes for a small housing with 5,000 nodes; several hours for 50,000 nodes, so simplify the part or use a larger mesh first.

**One part striking another** (F20): use "Transient (full method)", add contact between the two parts, and enter **Starting velocity m/s part:x,y,z**, for example "Block: 0, 0, -0.5". Separate several parts with /; parts not listed start at rest. The result gives each part's final velocity. When there are no other loads, the energy balance is checked as well.

**Remote points, motors not modelled, elastic supports** (F19): add a row to the "Remote points" table, choose the type, select faces in the 3D view, click "Selected faces → remote points", then fill in the parameters.

- **Remote load**: a force acting at a point off the face, e.g. "Remote point mm=500, 0, 0; Force N=0, 0, 100". The moment follows from the distance.
- **Remote support**: displacement and rotation given at a point off the face. Write 0 for held; leave blank for free. The result gives the reaction force and moment.
- **Added mass**: a motor or gearbox that is not modelled. Give mass, centre of mass and three moments of inertia. **Fill in the inertia when a heavy item is mounted far out**: in the verification problem, leaving it out raises the second frequency by 10 %.
- **Elastic support**: foundation or pad, given as stiffness per area.

You choose the coupling:

- **Rigid**: the faces move as one block; suits a face with a thick flange bolted on. Do not use stresses near it for design.
- **Deformable**: the faces can deform and gain no stiffness; suits thin or soft mounting faces.

When reading results:

- Linear analyses only: not together with plasticity, large deformation, contact or bolts.
- A rigidly coupled face must not share an edge with a fixed or bonded face; the program refuses and says why.
- A spring or elastic support more than a million times stiffer than the part is judged **unknown**, most likely a unit error. To hold a face completely, use a fixed or remote support.

**Deformation animation** (F19): after a run click **Deformation animation**, choose the static deformation or a mode, and a moving GIF is saved in the run folder. For static results the scale factor is written on the picture. A mode has shape but no magnitude, so its colours are not real displacements.

**Large deformation of shells** (F15): write "large deformation=yes" in the static step. With a prescribed displacement the curve passes the highest load and marks the peak. Where load and displacement both turn back the solver cannot continue; it stops and says so.

**Bolt preload relaxation** (F15): set the parts to "Creep", add bolts and contact as usual, and use a "Creep" step. **Result curves** shows tension against time for each bolt, and the report states how much is left and whether the joint still holds. Coarser time increments overestimate the remaining tension, so leave the increment check on. Embedding of threads and washers, temperature changes and self-loosening under vibration are not covered.

# Way 2: draft from one sentence (Pro)

1. Select the part in the 3D view or the tree and click **Draft from one sentence (AI)**.
2. Write one sentence that says:
   - the part and its material ("45 steel, quenched and tempered", "6061-T6");
   - where it is fixed or how it is supported, using visible features ("the end face on the Ø70 flange end", "the two Ø12 bearing seats restrain radial motion only");
   - which loads act where, how large, in which direction ("a peak torque of 92.5 N·m on the Ø42.75 spline section", "2 kN vertically down");
   - what to compute (static by default; "also the first 4 natural frequencies", "buckling").
3. Click **Draft**. The program first recognizes the part's faces (cylinder diameters, plane positions and orientations); AI proposes constraints and loads from your sentence; the program checks every item: the faces exist, numbers and units come from your words, directions make sense. Proposals that fail are not used; they are listed with the reason.
4. Check the constraints and loads in the 3D view. Where AI is unsure it **asks** (for example "I chose F6 as the fixed face; tell me if you meant F8"). Fix or complete things in FEM, or decide nothing is needed, then tick "All questions handled".
5. Enter who confirms and click **Confirm study**. Unconfirmed studies cannot be solved.

![One-sentence drafting](img/en-draft.png)

The more specific the sentence, the fewer questions. Missing numbers (a load magnitude, say) are never invented; AI asks for them.

You can also describe bolts, temperatures and fatigue, for example:

- "The cap is clamped to the housing by 4 M8 class 8.8 bolts in the four tapped holes, preload 12 kN each";
- "the +z end face is at 80 °C and the -z end face at 25 °C";
- "fully reversed, 2000 times a day for 10 years, surface factor 0.9, size factor 0.85".

A tightening torque without a torque coefficient, or a missing surface or size factor, gets a question, never a guessed value.

The program then checks the faces AI chose against your words once more and asks when they disagree (it neither changes nor rejects them; you decide): you wrote Ø42.75 but a Ø42 segment was chosen; you wrote z = 297, -z face or end face but the chosen face is elsewhere or of another kind; you wrote "two" or "four edges" but only one was chosen; a magnitude or direction was quoted from another sentence; a support or load you described was not drafted at all. Questions AI has already asked are not repeated.

# Geometry preparation

With supplier assembly STEP files and real parts, the first hurdle is often the geometry: several parts in one STEP, small gaps between parts, sliver faces and small fillets that are hard to mesh. Click **Geometry preparation** (before "Analysis setup"). The program first runs a geometry check and lists what it finds:

| Item | Meaning | When ticked |
| --- | --- | --- |
| Overlap | Solids overlap inside one STEP or between parts | Cannot be ticked: fix it in CAD (for a press fit, define a contact in Analysis setup) |
| Split assembly | Several solids in one STEP | Split into separate parts; the split parts appear in the model tree, each gets its material in Analysis setup |
| Candidate connection | Two parts touch (coplanar or coaxial faces) | Bonded by default, can be changed to contact; created as FEM tie / contact objects |
| Gap | A small gap between two parts (above the Boolean tolerance, below the element size) | Bonded across the gap (position tolerance = gap × 1.5) |
| Narrow faces | Sliver faces narrower than 1/10 of the element size | Merge faces on the same surface; a loaded face must keep its area |
| Small feature | Fillets and holes with a radius up to the element size | Removed for meshing only; faces with loads, supports or connections cannot be removed |
| Uniform thin wall | Paired faces at a constant distance (at most 1/10 of the part size) | Midsurface, analyzed as a shell with the measured thickness |
| Straight prismatic member | A straight bar at least 10 times as long as its section (rectangle, circle, pipe, box) | Extracted as a beam |
| Symmetry plane | A mirror plane of the geometry (through the centroid) | Cut in half or to a quarter, symmetry constraints on the cut faces, reactions written back for the whole part |

How to use it:

1. Select the parts (or open an existing analysis) and click **Geometry preparation**. Parts not yet taken over by Analysis setup are taken over here (STEP exported, numbered); you choose the materials later in Analysis setup.
2. When the check is done, the items are ticked by the program rules: split assemblies, bond touching faces and gaps, merge narrow faces, remove small features that are not blocked. Midsurface, beams and symmetry cuts depend on what you want to analyze and are not ticked by default.
3. (Pro) Write what you want to analyze and click **AI suggestions**: for each item the AI says whether to do it, why, and how it affects the results (for example "you want the stress at the hole fillet, so keep that fillet" or "the load is on one side only, so no symmetry cut"). The program checks every suggestion and rejects those that break the rules, with the reason; items the AI did not decide are left to you.
4. Click an item to select its location in the 3D view. Adjust the ticks and click **Apply**. The original model is not changed: split parts and "Prepared geometry" in the model tree are new objects. "Prepared geometry" is hidden by default: select it in the tree and press Space to see it. Supports and loads still go on the original (or split) parts.
5. Then continue with **Analysis setup** and **Compute and check** as usual. The "Geometry" section of the report states the Boolean tolerance and every preparation step.

Rules:

- If a removed feature is near the maximum stress (within two element sizes), the stress conclusion becomes **unknown**, with a note that a fillet was removed there for meshing.
- Symmetry cuts are for static analysis only and, in this version, not with connections, load cases or fatigue. The geometry, supports and loads are all checked for mirror symmetry; if anything is not symmetric, the whole part is analyzed and the reason is stated.
- Midsurfacing needs a uniform wall; otherwise the part stays solid and the two faces are named. Beams support four sections: rectangle, circle, pipe and box.
- STEP, IGES and BREP are read; Parasolid and native CAD formats have no usable open-source reader and cannot be read.

# Compute and check

After you click **Compute and check**, the software:

- solves on three meshes from coarse to fine and checks that the results converge;
- checks that the external loads balance the support reactions;
- checks whether the peak stress sits at a singularity caused by a sharp corner or point load (stress there grows without limit as the mesh is refined and cannot be used for judgement).
  If the three levels keep growing, a 4th level is added before deciding: a smooth stress concentration (hole, fillet) converges with one more level; only a maximum stress right at an unfilleted inner corner (concave edge) or a line load is called a singularity, with its distance to the edge, which edge it is (radius and centre for a circular edge) and the nearest point — fillet that edge and run again; at a concave edge three levels are enough and no 4th is computed. Otherwise the verdict is unknown and you should refine further; if the stress grows faster and faster, the check says it looks like a sharp corner or a point load, so inspect that spot. Unfilleted concave edges elsewhere on the part are listed in the check notes — do not read stresses there. If the mesh exceeds the element limit, the small face (fillet, hole) that forced the fine mesh is named.

Before solving it also checks the supports (one vibration run with supports only, on a coarse mesh):

- if the loads can move the part (for example a torque with only a radial support), it **does not solve** and names the missing constraint (such as "rotation about X"); add a support or symmetry plane and run again;
- if some motion is unconstrained but the loads do not drive it, it solves; the check "Supports sufficient" is **unknown**: stresses are usable, displacements are not;
- a load placed on a fixed face is refused (the force would go straight into the support); a safety factor above 10,000 prompts you to check where the loads are.
- in modal analysis the number of frequencies below 1 Hz must match the rigid-body motions the supports allow; a mismatch (extra ones may be a mechanism) is **unknown** and nothing is silently dropped.

After a small-deformation static solve (the default) two more checks run:

- **Buckling**: when the part carries significant compression (minimum principal stress below −0.2 × the peak equivalent stress), a linear buckling run with the same loads is added. A buckling factor below 1 (the part buckles under this load) is **fail** and the static result is not usable; between 1 and 3 is **unknown** (design against buckling); 3 or more passes.
- **Small-deformation assumption**: an element rotation above 0.1 rad, or a peak displacement above 5 % of the part size (bounding-box diagonal), is **unknown** with an estimate of the small-deformation error; switch on "Large deformation" in the step and run again.

Other checks:

- **Local mesh quality**: if the elements around the peak stress or peak displacement (within twice the element size) include a badly shaped one (gamma < 0.1) or a flat one (largest dihedral angle > 165°), the verdict is **unknown** and the location is given — a good mesh overall does not mean the spot that matters is good.
- **Harmonic response**: the peak stress amplitude over the whole model is computed at every frequency; the frequencies of the displacement peak and of the stress peak are reported separately (a small part vibrating locally moves little but is highly stressed, so the two often differ). The mode-truncation check compares stress as well as displacement.
- **Transient heat**: the lowest and highest temperatures over the whole run must stay within the range of the initial and prescribed temperatures; going outside by more than 1 % of the temperature span (spurious cold or hot spots) is **unknown**. When the duration is very short for the mesh, fewer increments are used automatically.

Some defaults (ADR-0249):

- **Bonded connections**: the side with the finer mesh is used as the slave automatically (previously face a was always the slave, and a coarse slave gave wrong interface stresses).
- **Bearing supports**: a cylindrical support that leaves the tangential direction free (used as a bearing) by default constrains only a ring 1 mm wide in the middle of the bearing seat, so the shaft can tilt slightly; write `band_mm: 0` to constrain the whole face. Modal results state how the supports were modelled and remind you when no added mass (pulleys, rotors) is included.
- **Solver**: for large models (80,000 nodes and up) a trial run before the solve extrapolates time and memory and picks the direct solver or the iterative ITERATIVE CHOLESKY (see "Large models" below). If an iterative result has a reaction-balance error above 0.1 %, or it is still running at 3 times the estimate, the model is re-solved with the direct solver and the result notes say so.

Wording and evaluation (ADR-0249):

- **Transient peaks**: the peak displacement and stress are not taken only at output times; they are searched with 20× finer sampling near the peaks. When the output interval exceeds 1/10 of the shortest mode period, the checks say that peaks on the time curves look low and suggest an interval.
- **Elastoplastic**: a linear-elastic run comes first; if the peak stress stays below yield, the linear result is given with "no yielding". When the load cannot be fully applied, the result says this is the plastic limit and how many times the target load it is. Write non-coplanar symmetry faces as separate items.
- **Near supports**: the zone excluded from the evaluated peak stress is sized from the part (at least 1.5 × diagonal / 30) and no longer shrinks with mesh refinement; the result gives the excluded size and the distance from the evaluated point to the support. Planar fixed supports also report membrane + bending stress on the section, computed from the support reactions (close to the beam-theory reading).

Contact (ADR-0249): when a curved face (sphere, cylinder) presses on a plane, the Hertz contact radius is estimated and compared with the element size at the contact (at least 3 elements across). If the mesh is too coarse the verdict is **unknown** — forces and displacements are usable, contact stresses are not — and the run is repeated once with the mesh near the contact refined to 1/5 of the contact radius; a peak contact pressure above yield is flagged as local yielding.

Contact checks (F4):

- **Solver contact self-test**: before a run with contact, a small test model is solved with the current CalculiX to see whether contact forces come out equal and opposite. Some builds (the CalculiX 2.22 shipped with FreeCAD and with the WenQuest CAD v0.19 installer, among others) do not balance surface-to-surface contact forces; if the self-test fails the overall verdict is **fail**, with advice to switch to a CalculiX that passes it (on Windows, the MSYS2 build 2.23). The problem follows the build, not the version number; see docs/wenquest-fea/调查-CalculiX-2.22-接触.md.
- **Action–reaction**: when the two parts are connected only by that contact pair, the contact forces from each part's own equilibrium must be equal and opposite; a mismatch above 1 % is a **fail**.
- **Penetration**: if the max penetration exceeds 10 % of the element size at the contact, the penalty stiffness is raised tenfold and the run repeated once; still too large is **unknown**.
- **Initial gap**: the distance between the two faces is measured before solving; no touching anywhere, or what looks like unintended interference, is reported.
- **Stabilizing springs**: a part held only by contact (a block resting on a base with no other support, say) gets very soft springs to ground so it cannot drift away; the share of the total load they carry is reported, and above 1 % the verdict is **unknown**.

Temperatures and supports:

- With a temperature load (or a thermo-mechanical run) the part temperature is compared with the material's melting point and the upper temperature its properties are valid for: at or above melting the run is **refused**; above the valid range it is **unknown** and no safety factor is given (properties are room-temperature values; strength loss and creep at high temperature are not included); a material without these two properties in the library is also **unknown** — nothing is guessed.
- Every support and load must actually reach the solver input: a face with no mesh nodes, or a card that was not written, **refuses** the run and names the item. Thermo-mechanical runs now accept fixed, cylindrical support, symmetry, prescribed displacement, force, pressure, torque and moment; elastic supports and other types are **refused** (they used to be skipped silently).

Large models (F3):

- **Mesh size**: enter "Mesh size (mm)" at the bottom of "Analysis settings"; empty means automatic (bounding-box diagonal / 30). The free edition is limited to 200,000 elements; Pro has no limit.
- **Pre-solve estimate**: for models of 80,000 nodes and up, a trial run at about 1/6 of the nodes estimates how long the solve will take and how much memory it needs, and picks the solver. If the estimate is over 1 minute you are asked whether to compute; if the refinement levels of the convergence check add up to more than 5 minutes you are asked again — answering "No" keeps the level-1 result and records the convergence check as not done.
- **Progress and Stop**: a small window shows which level is running and for how long; click **Stop** at any time — it stops within seconds, keeps no partial result and leaves the previous result unchanged. Computations started in the interface have no time limit; unattended ones (scripts, batches) are capped at 30 minutes per solve.
- **In parallel**: levels 2 and 3 of the convergence check and the accompanying buckling check do not depend on each other; with two or more cores and enough memory they run at the same time, with results bit-for-bit identical to running them in sequence.
- **For reference**: on a 4-core, 16 GB server, level 1 of a 435,000-node hollow shaft takes about 3.5 minutes; level 1 of a 1.16-million-element housing takes about 21 minutes and 6 GB, and the full three-level convergence check about 82 minutes.

Meshes and elements (F5):

- **Swept hexahedra**: next to "Mesh size", "Elements" can be set to "Swept hexahedra (quadratic, C3D20R)" or "(linear incompatible-mode, C3D8I)". Only for parts that are one cross-section extruded along a straight line (plates, profiles, shaft sections, keys): the end faces are found automatically and the part is meshed in layers through its thickness or length, all hexahedra; for the same accuracy far fewer elements than tetrahedra (thick-walled cylinder: 1,400 vs 17,000, displacement within 0.007 %). Parts that cannot be swept still use tetrahedra, and the result and report say why. This version takes hexahedra for linear static, modal and buckling; plasticity, contact, bonded, connection elements and dynamics say they are not supported.
- **Sizing by wall thickness**: where a wall is thin (three times its thickness is still below the mesh size) elements are reduced to at most three times the wall thickness, so quadratic elements do not invert.
- **Only bad elements straightened**: if a few elements are too distorted after going quadratic, only their edges are straightened (count and positions in the result), instead of the whole mesh.
- **Small fillets over the limit**: when an element limit is set and curvature refinement on a small fillet would exceed it, the minimum size is raised and the mesh redone so the solve completes; that face is not refined and "Mesh quality" is **unknown** (stress there is underestimated).
- **Where bad elements are**: badly shaped elements are listed with their centroid and distance to the max-stress point.
- **Shells**: S8R can be chosen (quadratic quads; four-sided faces get a structured mesh); results give top surface, mid-surface (membrane) and bottom surface; linear buckling is available; symmetry is given on shell edges.
- **Beams**: results add beam-axis displacement, section rotation and section forces (axial, shear, torque, bending; maximum and location). Section forces come from an independent Timoshenko beam program and are a conclusion only when it agrees with the CalculiX axis displacement within 1 % ("Beam cross-check"), otherwise **unknown** with a hint to refine. Box sections added; rectangular sections mainly in torsion get a note that CalculiX is about 19 % too stiff in torsion; a section orientation almost parallel to the beam axis is refused before solving.

Before solving it also checks the supports (one vibration run with supports only, on a coarse mesh):

- if the loads can move the part (for example a torque with only a radial support), it **does not solve** and names the missing constraint (such as "rotation about X"); add a support or symmetry plane and run again;
- if some motion is unconstrained but the loads do not drive it, it solves; the check "Supports sufficient" is **unknown**: stresses are usable, displacements are not;
- a load placed on a fixed face is refused (the force would go straight into the support); a safety factor above 10,000 prompts you to check where the loads are.
- in modal analysis the number of frequencies below 1 Hz must match the rigid-body motions the supports allow; a mismatch (extra ones may be a mechanism) is **unknown** and nothing is silently dropped.

The overall credibility verdict is one of three:

- **Pass**: the results can be used to judge strength and stiffness; static results include a safety factor (based on the material's yield strength).
- **Fail**: the results are not credible and no safety factor is given; the message says which check failed and what to change (refine the mesh, change supports, avoid sharp corners).
- **Unknown**: data is missing, so no verdict is possible (for example the material has no yield strength). Missing data always gives "unknown", never "pass".

![Results](img/en-results.png)

# Design variants: change dimensions and solve again

Click **Design variants** when you want to know how much each result changes if a wall goes from 6 to 10 mm, or to find the lightest dimensions that are still strong and stiff enough. Set up loads, supports and material in "Analysis setup" first.

1. **Tick the quantities to change** and enter lower and upper limits; enter a step if only certain sizes are available. The list contains part dimensions, load magnitudes and shell thicknesses.
   - **Unnamed sketch dimensions are not listed**: give them a name in the sketch. Expression-driven dimensions are not listed either; change the one they depend on.
   - To compare materials, enter two or more material IDs.
2. **Choose how to search**:
   - **I list the designs**: one per line, e.g. "Thicker: a=10, b=8". Quantities you leave out keep their current value. With one quantity ticked, designs can be spread evenly over its range.
   - **Give a goal and limits**: e.g. goal "Lowest mass", limit "Maximum displacement at most 1". At least one limit is required.
   - Limits can be entered in both cases; when you list the designs, the table shows which ones meet them.
3. Click **Start**. After the first design you are asked first if the estimate exceeds 5 minutes. You can stop at any time; solved designs are kept and the run continues when you click again.

**Say it in one sentence (Pro)**: write a sentence at the top, e.g. "vary the base and wall thickness between 4 and 12 mm, keep the deflection below 1 mm, find the lightest", and click **Draft**. The AI only fills in the tables; it does not start solving:

- Only numbers you wrote are used. Ranges you did not give are set to ±30 % of the current value, and this is stated.
- You are asked when a number in your sentence was not used, when a limit is missing, or when a goal has no concrete value (such as "20 % lighter").
- Check what was filled in, then click "Start".

**Reading the results**:

- **Every number in the table was solved**: each design was rebuilt and meshed again.
- "Cannot be built" means the model cannot take these dimensions (for example, a fillet does not fit). The reason is in the "Verdict" column.
- **The selected design** is checked again in full with finer meshes. If the verdict is "unknown", the text below names the item that did not pass and what to do. All other designs used one mesh: use them for comparison, not for conclusions.
- **Curves**: points marked "solved" were computed; lines marked "predicted" are inferred from the solved designs and only show the trend.
- "Which quantity matters most" is sorted by influence. Changing a dimension with a small share does little.

**Please note**:

- Dimensions are changed on a **copy** of the model; your file is not touched. Once you have chosen a design, enter the dimensions in your model and click "Compute and check".
- The selected design is the best one found, not necessarily the best in the whole range. If a dimension "ended near its upper limit", widen the range and search again.
- Stress is harder to predict than displacement. When stress is the limit, expect ten or so more solves.
- Only linear analyses of **one part** are supported: static, frequency, buckling. Contact, plasticity, bolts and cracks are not. Neither are remote loads, patch loads and probes placed by coordinates, because coordinates do not move with the dimensions.
- Parts that are plain STEP files without a feature tree cannot change dimensions, but loads and materials can be varied.

# Topology optimization: remove unneeded material (Pro)

Click **Topology optimization**. The program finds the material that does no work under the present loads and supports, removes it, turns the result back into a solid, and checks its strength with a full finite element analysis. First set up a static study of one part in “Analysis setup”.

![Topology optimization](img/en-topology.png)

**Rather not fill in every field?** Write one sentence at the top, such as “Cut the weight in half, milled from the top only, walls at least 8 mm”, and click **AI draft**. AI only picks up numbers you wrote; the program checks them, fills in the fields below and asks about anything unclear. Review it, then click Start.

1. **Draw the part “fat”.** The part is the limit: material is only removed, never added outside.
2. **Goal**: choose one of two.
   - **By safety factor: lightest**: enter a safety factor (such as 2) and, if you like, a displacement limit. The program tries different amounts of material, redoes the finite element analysis each time, and gives the lightest shape that meets it; every try is listed below. If the original part itself falls short, it says by how much and does not optimize. If it says “Strength is not the limit”, reduce the minimum wall to go lighter. About an hour for a small part, several hours for a large one. If you stop early, a design that already meets the requirement is kept, but without the full check.
   - **By material share: stiffest**: enter the material to keep (%), for example 35. To compare, write several, such as 50, 35, 25; the table lists the weight and stiffness of each.
3. **Minimum wall thickness**: how thick the thinnest wall or bar should be. The line below then tells you the cell size and roughly how long it takes. Smaller is slower.
4. **Keep**: loaded and supported faces are kept automatically, and you can change the depth. For other mounting faces, select them in the 3D view and click “Add selected faces”.
5. **How it is made**: nothing to choose for 3D printing. For one-side milling, two-side milling or a mould, choose the tool or mould direction and the result has no undercuts; for plates and extrusions choose “Uniform section”. You can also ask for left/right, front/back or top/bottom symmetry.
6. Click **Start**. The shape emerges step by step in the 3D view; you can stop at any time.
7. Select a design in the table and click **Put the selected design in a new document**: the new part, its loads and the re-check results are all there, and contour plots and reports work as for any study. Your original file is not touched.

**What the program checks for you**: whether the grid is fine enough, loaded and supported places are joined, the volume is right, nothing is too thin, there are no undercuts, the new part is as stiff as predicted, and finally the full trust checks. If any one fails, the verdict is **unknown** or **fail**, with the reason and the fix below, and no safety factor is given.

**You can go on editing the new part.** The “Model” column in the table tells you which kind it is:

- **Sketch, editable** (when “Uniform section” was chosen): after placing it in a new document, double-click the sketch to change radii and hole positions; the pad length is the thickness, just like a part you drew yourself. Supports and loads stay on their original holes and faces. After a change the title says “changed, not verified”; click “Compute and check” to run it again. Radii are fitted values, not rounded.
- **Smooth surfaces** (all other cases): a solid made of a few hundred smooth surfaces. Any CAD program can open it, and you can drill, cut and fillet it. It has no sketch dimensions, but you can thicken or thin a spot:
  1. select the design in the table, click **Show selected design** and pick a point on the blue shape;
  2. enter how many millimetres to add (negative: remove) and how far around the change reaches, then click **Add picked point**. Only the picked side moves, not the opposite side; faces of the original part and kept regions do not move;
  3. click **Change shape**; the new shape takes about a minute. The safety factor is withdrawn at this point;
  4. if you like it, click **Verify again** to recompute with the original loads. A safety factor is given again only if every check passes.
  Every run starts from the unchanged shape, so you can delete a row or edit a number in the table.
- **Facets**: used when neither of the above worked; the reason is stated below the table. Fine for analysis and printing, hard to edit.

**Please note**:

- Optimizing by material share looks at stiffness only; judge strength from the re-check. Optimizing by safety factor covers static strength (against yield) and displacement. Neither covers fatigue or vibration; run those separately in the new document.
- The re-checked stress is that of a smooth surface; the roughness of a printed part is not included.
- If no strength is shown after a change, it has not been verified yet. Do not use the old safety factor.
- The shape found is a very good one, not guaranteed to be the best; the result says how far it is from the stiffest shape in theory.
- **It is slow**: ten minutes or more for a small part, an hour or two for a large one, most of it for the re-check.
- One part, linear static, loads on faces only. Studies with gravity, centrifugal load, temperature, contact, bolts or plasticity are not accepted.

# Reports (Pro)

Click **Report**, then choose the report language, enter a report number (optional), revision and reason, and decide whether AI should write the "explanation and suggestions". The report contains the conclusions, the study and its basis (material sources, constraints and loads, mesh), the check results, contour plots, a reviewer checklist and traceability data (fingerprints of the study, the results and the part files).

- The Chinese and English reports contain exactly the same numbers and the same result fingerprint.
- The AI explanation is checked paragraph by paragraph: it may only quote numbers from the program, and a paragraph with anything that does not match is dropped; the report states which paragraphs were dropped and why.
- The explanation may not contain any word that expresses a quantity ("three mesh levels", "half", "twofold" all count); values appear only through the program's placeholders. It may not say the part passes, is safe, is strong enough or is ready for production. A check verdict it states must match the result file, a placeholder must follow its own quantity (only a displacement after "maximum displacement"), and the reason for withholding the safety factor must be the one in the result file.
- Relations such as "increases with mesh refinement", "very close" or "lower than the yield strength" are proposed by the AI and judged by the program against the results; only true ones are written into the report, false ones are dropped.
- Every kept sentence ends with a mark: [checked] means the program has compared it with the result file; [to verify: location / standard / extrapolation / guess / cause] means the content is not in the result file and an engineer must judge it.
- The revision record (the `.record.json` next to the report) stores the key quantities (maximum stress, maximum displacement, safety factor, natural frequencies), a relative tolerance (0.001 by default) and the linear equation solver used. To recheck later, run `python -m assist.fea recheck study.json --record report.record.json`: consistent when every key quantity is within the tolerance, inconsistent when one is not, unknown when data is missing. The result fingerprint only proves the same computation — a different solver (direct / iterative) or thread count changes the last digits — so a recheck compares within the tolerance, not by fingerprint.
- Every check item judged "fail" or "unknown" states two things: the reason and the fix. The report's trust-check table has separate "Reason" and "Fix" columns, and the review checklist has a "Fix" column; when no safety factor is given, the report names the items that did not pass and says to apply each fix and recompute.
- If you doubt a result or find it wrong, record it with `python -m assist.fea question study.json --result result.json --text "your words"` (or let the AI assistant call `fea_question`): the program writes the study, your words and the result fingerprint at that moment as a regression-case draft in `fea-regression/pending/` next to the result. Drafts never enter the tests on their own; after checking, an engineer confirms with `python -m assist.fea regress-confirm draft --by NAME --public` (if the result was right, it is locked; if it was wrong, add `--expect corrected --value key=correct_value`). `--public` confirms the part may be published; parts that cannot be published stay on your machine.
- If the study was changed after solving, the software asks you to solve again before reporting.

Sample reports are in the folders of getting-started examples 2 and 3 (`sample-report.zh.pdf`, `sample-report.en.pdf`).

# Thermal analysis and fatigue

**Thermal · fatigue** in the Solve menu opens a window for:

- thermal analysis: pick a part, pick faces for thermal boundary conditions, and compute the temperature field and thermal stress on this computer; tick "Transient" and enter duration, steps and initial temperature to follow the temperature over time, with a max / mean temperature–time chart at the end;
- fatigue life: computed from the static result of the latest "Compute and check" and a load spectrum. Only for a single linear-elastic solid part, a single reference load, and a result whose credibility verdict is "pass".

# License

1. Help → **WenQuest FEA: License…** shows whether this is the free or Pro edition and the activation code of this computer.
2. After buying Pro, send us the activation code; when you receive the license file (`.json`), click **Import license file…**.
3. The license is checked offline. When it expires, the program returns to the free edition; existing models, results and reports are unaffected.

![The license window](img/en-license.png)

The license file is stored in your user folder at `.freecad-ai-parts\license.json`.

# AI key and your data

- One-sentence drafting and AI explanations need an API key for an AI service: DeepSeek in China, Claude elsewhere, switching automatically to the other on errors. Enter it under Help → **WenQuest FEA: AI key…**.
- The key is stored only in your user folder (`.freecad-ai-parts\.env`), never in the installation folder.
- Only your sentence and the list of part features recognized by the program (face numbers, types, sizes) are sent to the AI. **Model files are never sent.** Part models and results stay on your computer.
- Every report states which AI service and model were used.

# Frequently asked questions

**"Compute and check" says no constraint or load references a part yet.** Apply FEM's fixed, force, pressure and so on to faces of the part first.

**"This is a WenQuest FEA Pro feature".** The free edition explains which Pro features the study uses. Remove them, or import a Pro license.

**One-sentence drafting asks many questions.** Describe support and load locations by visible features (diameters, end faces, which side) and give every number with its unit.

**The credibility verdict is "fail".** Read the message: common causes are a coarse mesh, stress concentration at a point load or sharp corner, or insufficient supports. Change as suggested and solve again.

**Only a Word report, no PDF.** Install LibreOffice and create the report again.

**Results differ a lot from a hand calculation.** First read the credibility verdict and check notes, then compare with a similar problem in the verification manual. If in doubt, send us the FreeCAD file and the report.

# Verification and support

- The *WenQuest FEA Verification Manual* (Chinese and English) is in the Start menu. Every number in it was computed by running the tests of that software version.
- Results must be reviewed by a qualified engineer before use.
