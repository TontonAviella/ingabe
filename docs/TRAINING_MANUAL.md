# Ingabe Training Manual

**A guide for farmers, insurers, agronomists and agricultural scientists in Rwanda**

---

## Table of Contents

1. [What is Ingabe?](#1-what-is-ingabe)
2. [Signing In](#2-signing-in)
3. [Your Maps](#3-your-maps)
4. [The Map Workspace](#4-the-map-workspace)
5. [Adding Data](#5-adding-data)
6. [Working with Layers](#6-working-with-layers)
7. [Sage, Your Assistant](#7-sage-your-assistant)
8. [Drone Images](#8-drone-images)
9. [Vegetation from Satellites](#9-vegetation-from-satellites)
10. [Weather, Drought and Crop Risk](#10-weather-drought-and-crop-risk)
11. [Insurance](#11-insurance)
12. [Soil and Water](#12-soil-and-water)
13. [Radar: Through the Clouds](#13-radar-through-the-clouds)
14. [Land Cover](#14-land-cover)
15. [Rwanda's Districts, Sectors, Cells and Villages](#15-rwandas-districts-sectors-cells-and-villages)
16. [The Knowledge Brain](#16-the-knowledge-brain)
17. [Data Sources and Update Times](#17-data-sources-and-update-times)
18. [Common Workflows](#18-common-workflows)
19. [Troubleshooting](#19-troubleshooting)
20. [Glossary](#20-glossary)

---

## 1. What is Ingabe?

Ingabe is a map you use in your web browser, with an assistant called **Sage** that answers questions about Rwanda's fields, weather and crops. You do not need to know GIS: you add your drone images or field shapes, then ask Sage in plain language.

**What you can do:**

- Upload drone orthophotos and field boundaries and see them on a map
- Ask Sage how green or stressed a field is, where the problem patches are, and how two flights compare
- Get vegetation (NDVI), drought, rainfall, forecast, soil and soil-moisture information for any district, sector, cell, village or field in Rwanda
- Get an insurance view of a place: rainfall against the season, drought indices and trigger status
- Add reports and documents that Sage can read and quote

**Who it is for:**

| User | Typical questions |
|------|------------------|
| **Farmers** | How is my field doing? Will it rain this week? |
| **Insurers** | Is the drought trigger met in this sector? How reliable is the rainfall record? |
| **Agronomists** | Where are the stressed patches? What stage are the crops at? |
| **Scientists** | What do the indices, anomalies and trends say, and from which data? |

---

## 2. Signing In

- Open Ingabe in your browser. If you are not signed in, it takes you to the sign-in page.
- If your session ends while you are on a map, a **Sign in** button appears; click it to go on.
- **Team**, at the foot of the rail on Home, shows the teams you belong to and your role in each (Owner, Admin or Member). Pick the one you work for now, or **Yourself, in no team**. The people of your team are one click further.
- **Account**, beside it, holds your industry and **Sign out**.

---

## 3. Your Maps

**Home** shows your maps: those you made and those shared with you, 12 on a page, in the industry you work in (Agriculture or Telecom Towers).

- **Another industry:** click its tab above the maps. Each tab says how many maps it holds. This changes only what you see and where your new maps go. It does not change your team's industry or what anyone else sees.
- Before you have chosen an industry, you see the maps of all of them. To choose, open **Account** → **Your industry…**.

| Action | How |
|--------|-----|
| Make a map | **New map**. It belongs to the industry you are looking at. |
| Open a map | Click its card |
| Delete a map | Click the bin in the corner of its card (your own maps only). A note says it is deleted; **Put it back** on that note undoes it. |
| Bring a deleted map back | **Recently deleted**, then **Put it back** on its card. It returns with its layers and its chats. |

Each card shows a picture of the map, its name and when it was last edited.

---

## 4. The Map Workspace

```
+-----------+----------------------+--------------------------------------+
| Home      | Answers           x  | Name of the map   [Share]       [+]  |
|           |                      | District › Sector › Cell › Village   |
| Answers   | What this photo      |                                 [-]  |
| Fields    | tells, one line      |                             compass  |
| Ask Sage  | for each question    |            the land           Whole  |
| Layers    |                      |                               farm   |
|           |                      |    [ Ask about this photo…     ^ ]   |
+-----------+----------------------+--------------------------------------+
   the rail    what you opened        the map
```

The **rail** is at the left; on a phone it runs along the bottom. Each name on it opens one thing beside the map. Click the same name again, or the **x**, to see the whole map.

| On the rail | What it holds |
|-------------|---------------|
| **Home** | All your maps |
| **Answers** | What the photo on this map tells you |
| **Fields** | Every plot and field, with its size and what is known of it |
| **Ask Sage** | Your chats with the assistant |
| **Layers** | Everything that decides what the map shows |

### At the top of the map
The map's name (click it to change it), the place it lies in, and **Share**: who else may look at this map or work on it. Someone who may only look sees the answers, the fields and the layers, without the buttons that change them.

### Answers
Questions people ask of a farm, each with its answer in one line. Click one to read more; where there is something to see, it is drawn on the land. What the photo cannot tell comes after them, once for each reason. The words are the same for everybody. Plain words come first; the exact names and figures (such as NDVI) are under **More about this answer**, and a hard word is explained at the end of the answer that uses it.

One question, what to check on the ground, is answered by Claude, an AI model outside Ingabe, and only when someone presses **Take a close look**: parts of the photo are then sent to it. The answer lists what to go and see, and marks with letters the places it saw up close. It measures and counts nothing, and it can be wrong: go and look.

### Fields
Every plot on the photo, in one list, with its size and what is known of it. While Fields is open they are drawn on the land. Click one, in the list or on the map, to open its card.

Ingabe does not see everything a person on the ground knows, so you can put each one right:

| On the card | What it does |
|-------------|--------------|
| **What grows here?** | You say the crops |
| **Move its line** | You drag the corners to where the edge really is |
| **Name it** | Your own name for it. It keeps its number too. |
| **Not a field** | Takes the plot out of every answer. **Put it back** undoes it. |

To add a field Ingabe missed, click **Outline a field** and tap inside it. Choose the outline that fits, or **None of these** to draw it yourself, then **Keep**. Before you keep it, **This part too** and **Not this part** correct it with a tap.

Your word wins. Sizes, plant counts, answers and downloads follow the lines, names and crops you give. No land is counted twice: a field you outline takes its land from the plots it lies on, and it ends where another field begins. No two fields or plots can have the same name.

### Ask Sage
Questions to start from, your recent chats and the box to ask in (see [Section 7](#7-sage-your-assistant)). You can also ask from the box at the foot of the map, without opening anything. While Sage works, the button in the box stops it.

### The map itself
- At the right: **+** and **−**, the compass, and **Whole farm**, which brings all of your land into view. The scale is at the bottom left.
- Click a shape, a point or a photo's dot to see what it holds. The dot is amber while it is open, and the question box says that a question is about it. Close its card to ask about something else.
- A **Legend** appears when something on the map needs one.

---

## 5. Adding Data

Open **Layers** and click **Add a photo or file**:

### Upload drone or map files
Orthophotos, field shapes or points. You can also drag files onto the map.

| What | File types |
|------|-----------|
| Drone orthophotos and rasters | GeoTIFF (`.tif`, `.tiff`), `.dem` |
| Field shapes | KML/KMZ, GeoJSON (`.geojson`, `.json`), zipped Shapefile (`.zip`), GeoPackage (`.gpkg`), FlatGeoBuf (`.fgb`) |
| Points | CSV with coordinate columns |
| Point clouds | LAS/LAZ |
| Images | JPEG, PNG |

Files can be up to 5 GB. If an upload is interrupted, Ingabe offers to resume it. Its progress shows in **Layers**.

### Add a document for Sage
Reports, policies or guides Sage can read and quote: PDF, DOCX, XLSX, PPTX, TXT, MD or CSV, up to 50 MB. They go into the Knowledge Brain ([Section 16](#16-the-knowledge-brain)), not onto the map.

Satellite imagery, weather, soil and other Rwanda data are not added from this menu: ask Sage, and it adds them to the map for you.

---

## 6. Working with Layers

In **Layers** everything on the map has its own line, with an eye and a **…** menu.

| Action | How | Who sees the change |
|--------|-----|--------|
| Hide or show it | The eye | Only you, on this device |
| Rename it | Click its name and type | Everyone on this map |
| Make it lighter or stronger | **…** → **Strength** | Everyone on this map |
| Change its colour | **…** → **Colour** (shapes and points) | Everyone on this map |
| Bring it into view | **…** → **Go to this layer** | Only you |
| Read its table | **…** → **Open its table** (shapes and points) | Only you |
| Take it off the map | **…** → **Remove from this map**. **Put it back** on the note that follows undoes it. | Everyone on this map |

**The day a photo was flown** stands under the photo. When the file or the drone's own photos give a day, Ingabe offers it: say **Yes**, or **Another day**. Once the days are known, a field's card shows each flight side by side.

Below the layers is the ground they lie on. These three are kept on your device; other people keep their own.

- **Borders:** the lines of districts, sectors, cells and villages. They follow the zoom: districts when you are far out, villages when you are close. Point at a unit around the farm to see its name, the units it belongs to and its vegetation index (NDVI) for the latest week. When a unit has no value of its own, it shows that of the unit above and says so.
- **Hills in 3D:** the shape of the land.
- **Background:** Satellite, Streets, Light streets or Terrain.

**Changes to this map**, at the foot, lists what was added, removed or changed, and when.

**The table** shows 100 rows a page, with **Previous** and **Next**. Press Esc to close it.

To change how a layer is coloured beyond one colour (for example, colour fields by NDVI), ask Sage: *"colour the sectors layer by NDVI"*.

---

## 7. Sage, Your Assistant

Ask Sage in plain language. It finds the right data, runs the analysis, adds layers to the map when there is something to see, and answers in words.

### Good questions
- *"Show me Huye"*: draws the district boundary.
- *"List the sectors in Nyanza"* / *"How many villages does Ruhashya have?"*
- *"How green is Gatsibo right now?"*
- *"Will it rain in Musanze this week?"*
- *"Is Kayonza in drought?"*
- *"How healthy is my field in Farm_A_Orthophoto?"*
- *"Does the drought insurance pay out for maize in Bugesera?"*

### Tips
- **Name the place, or select it on the map.** Sector and cell names repeat in different districts; add the district (*"Busasamana in Nyanza"*).
- **Say who a report is for.** An insurance report can be written for a farmer, an insurer, an agronomist or a scientist: *"write it for a farmer"*.
- **Ask where a number comes from.** Sage names its data source and you can ask for the date of the data.
- **Some things Sage cannot do:** count buildings on the background picture, identify which crop is growing, or draw buffers and clip layers. Ask it what it can do instead.

---

## 8. Drone Images

Upload your orthophoto ([Section 5](#5-adding-data)), then ask Sage about it by name or say *"this image"*. What Sage can do depends on what the file contains, which it works out from the bands and the file name:

| Your file | What Sage can do |
|-----------|-----------------|
| **Any raster** | Describe it: area in hectares, bands, capture date, and a check that it is placed in the right location. Read the value at a point, the spread of values, or statistics inside a field shape. |
| **Ordinary colour photo (RGB)** | Estimate greenness and crop cover with GRVI, a colour-only index (this is *not* NDVI). Outline likely objects (houses, roads, trees) as a screening mask to review, not a final count. Group the image into hexagon cells that flag areas to inspect. When the photo is sharp enough to show single plants, **Fields** also says about how many plants each plot holds. |
| **NDVI or NDRE raster** | Give a plain-language health verdict for the crop and stage, find clusters of stressed plants, compare two flights (with the rainfall between them), and score an insurance trigger from two flights (triggers at 60 out of 100). |
| **Elevation model (DEM/DSM)** | Describe it and read values. |
| **Multispectral (5+ bands)** | Describe it and read values. Sage asks which band is which; computing NDVI from separate bands is not available yet. |

---

## 9. Vegetation from Satellites

Vegetation data comes from **Sentinel-2 L2A** satellite images (10 m) through **Digital Earth Africa** and the **Earth Search** catalog.

### Indices

| Index | Measures |
|-------|----------|
| **NDVI** | How green the land is |
| **EVI** | Vegetation where the canopy is dense |
| **NDWI** | Water in plants and soil |
| **SAVI** | Vegetation where soil shows through |
| **NDRE** | Chlorophyll and nitrogen |
| **NDBI** | Built-up areas |
| **NBR** | Burned areas |

### Reading NDVI

The same words stand on the map, in its legend and in the answers:

| NDVI | Usually means |
|------|---------------|
| below 0.1 | Bare soil or cloud (water reads below 0) |
| 0.1 – 0.3 | Thin plants |
| 0.3 – 0.6 | Green plants |
| 0.6 and above | Thick plants |

### Ask Sage
- *"NDVI for Gasabo district"*: the weekly district average.
- *"Which sectors of Huye have the lowest NDVI?"*: sector and cell values.
- *"How is the vegetation in this field over the last 30 days?"*: daily values for a field or any shape on the map.
- *"Map NDVI over Nyagatare"*: a coloured index layer from the clearest recent image.
- *"Find cloud-free Sentinel-2 images of Musanze this month"* / *"Show a true-colour satellite image of Rubavu"*.

---

## 10. Weather, Drought and Crop Risk

| Ask about | What Sage uses |
|-----------|----------------|
| **Past weather** (*"How much rain fell in Huye last month?"*) | Copernicus AgERA5 (about 10 km), which arrives about 8 days late; the most recent days are filled from Open-Meteo |
| **Forecast** (*"Will it rain in Ngoma this weekend?"*) | ECMWF, GFS, ICON and GraphCast combined, 1–16 days ahead, with a short risk summary |
| **Dry spells** (*"Any dry spells in Bugesera this season?"*) | Days below 2 mm of rain for 10 days or more, from AgERA5 |
| **Drought now** (*"Is Kayonza in drought?"*) | Vegetation Condition Index plus NDWI, per district: normal, watch, moderate or severe drought |
| **Vegetation alerts** (*"Any crop stress alerts?"*) | NDVI that dropped well below its recent normal |
| **Crop stage** (*"Is maize flowering in Musanze yet?"*) | The shape of the NDVI curve this season: dormant, green-up, peak, senescence or harvest |
| **Yield risk** (*"Is the harvest at risk in Gatsibo?"*) | The trend in NDVI over time. It flags risk; it is **not** a yield estimate in tonnes. |

---

## 11. Insurance

Ask *"agricultural situation report for Bugesera"* or *"is the parametric trigger hit for maize in Huye?"*. Sage puts together:

- CHIRPS rainfall for the season so far, and the SPI drought index
- Vegetation (NDVI) and radar, evapotranspiration and soil moisture
- Dry spells and the season's progress (Season A from 15 September, Season B from 15 February)
- Trigger status and the forecast

It works for a district, sector, cell or village, and can compare places.

*"How reliable is the weather data for insurance in Nyagatare?"* rates the last growing season that is over: how much better than guessing our rain record tells the days it rained, checked against CHIRPS, an independent satellite record: 0 is no better than guessing, 100 is every day right. It needs at least 80% of the season's days; with fewer, Sage gives no rating and says what is missing. It does not rate the amounts of rain: for those, compare the two season totals Sage gives.

For your own drone flights, see the insurance trigger in [Section 8](#8-drone-images).

---

## 12. Soil and Water

**Soil (iSDAsoil, 30 m, about 2020).** Ask *"soil properties at -1.95, 30.10"* or select a field. Topsoil (0–20 cm) and subsoil (20–50 cm). Available: pH, nitrogen, phosphorus, potassium, calcium, magnesium, iron, sulphur, zinc, aluminium, organic carbon, total carbon, clay, sand, silt, bulk density, cation exchange capacity, stone content, depth to bedrock, texture class and fertility class. By default Sage reports pH, nitrogen, phosphorus, potassium, organic carbon, clay, sand and texture.

| Soil pH | Meaning |
|---------|---------|
| below 4.5 | Extremely acidic; most crops struggle |
| 4.5 – 5.5 | Strongly acidic; liming usually helps |
| 5.5 – 6.5 | Moderately acidic; good for most crops |
| 6.5 – 7.5 | Neutral |
| above 7.5 | Alkaline; some nutrients are locked up |

**Soil moisture and water use (FAO WaPOR v3, 100 m, every 10 days).** Ask *"soil moisture here this month"* or *"how much water are crops using in Kirehe?"* (evapotranspiration).

---

## 13. Radar: Through the Clouds

Sentinel-1 radar sees through clouds:

- *"Estimate NDVI here from radar"*: when clouds hide the field, Sage estimates NDVI from the last 30 days of radar.
- *"Map flooded areas in Nyabihu after the rains"*: compares radar before and after, leaves out permanent water, and adds the flooded area to the map.

---

## 14. Land Cover

Land cover comes from the **ESRI / Impact Observatory 10 m annual land cover**, with the classes water, trees, flooded vegetation, crops, built area, bare ground, snow/ice, clouds and rangeland. It moves to the newest year by itself; each layer and each answer says which year it is.

Do not read a difference between two years as land that changed: from one year to the next the map changes the class of nearly one square in five, mostly crops for rangeland or back.

- *"How much cropland is in Bugesera?"*
- *"Add the land cover map for this area"* (all classes, or cropland only)

---

## 15. Rwanda's Districts, Sectors, Cells and Villages

Every map has Rwanda's 30 districts, 416 sectors, 2,148 cells and the villages.

- *"Show me Huye"*, *"Show me the sectors of Nyanza"*, *"Show me Southern Province"*: draws the boundaries.
- *"List the cells in Ruhashya, Huye"*, *"How many sectors does Musanze have?"*: exact names and counts. If a sector or cell name exists in more than one district, Sage asks which one you mean. If a name is misspelt, it suggests the closest ones.
- Coordinates or a click: *"Which village is at -2.60, 29.74?"*

---

## 16. The Knowledge Brain

The Brain holds what your team knows: fields, farmers, policies, claims, seasons, and the documents you add.

- **Add documents:** **Layers** → **Add a photo or file** → **Add a document for Sage** ([Section 5](#5-adding-data)).
- *"What do we know about Cyampirita?"*: searches the Brain.
- *"Which fields are under this policy?"*, *"Who owns the fields in Huye?"*: follows the links between entities.
- *"How has the NDVI of Cyampirita changed?"*: the history of one value, with drops flagged.
- *"Note that harvesting finished today on Kabeza"*: adds a dated note to an entity.

---

## 17. Data Sources and Update Times

| Data | Source | Detail | Updated |
|------|--------|--------|---------|
| District NDVI | Sentinel-2 L2A via Digital Earth Africa | 10 m, weekly district values | Nightly (2 AM UTC) |
| Field (parcel) NDVI | Sentinel-2 L2A via Digital Earth Africa | 10 m | Nightly (5 AM UTC) |
| Other indices and imagery | Sentinel-2 L2A (Earth Search, Digital Earth Africa) | 10–20 m | Searched when you ask |
| Vegetation alerts, yield risk, drought, crop stage | Computed from district NDVI | Per district | Weekly, Mondays (1–4 AM UTC) |
| Past weather | Copernicus AgERA5 (+ Open-Meteo for the latest days) | ~10 km | Daily, about 8 days behind |
| Forecast | ECMWF, GFS, ICON, GraphCast | 9–28 km, up to 16 days | When you ask |
| Rainfall for insurance | CHIRPS v2.0 | ~5 km | When you ask |
| Soil | iSDAsoil | 30 m | Fixed (about 2020) |
| Soil moisture, evapotranspiration | FAO WaPOR v3 | 100 m | Every 10 days |
| Radar | Sentinel-1 RTC (Planetary Computer) | 10 m | When you ask |
| Land cover | ESRI / Impact Observatory | 10 m | Fixed (2024) |
| Boundaries | Rwanda administrative boundaries | District to village | Fixed |

---

## 18. Common Workflows

### Check a field from a drone flight
1. **Layers** → **Add a photo or file** → **Upload drone or map files**, and choose the orthophoto.
2. Ask: *"Describe Farm_A_Orthophoto"* to confirm its area, date and location.
3. Ask: *"How healthy is the crop in Farm_A_Orthophoto?"*
4. If it is an NDVI raster: *"Where are the stressed patches?"*, then after the next flight *"What changed between the two flights?"*

### Make the fields match the ground
1. Open **Fields** and click a plot whose line, crop or name is not right.
2. **Move its line** to the true edge, say **What grows here?**, or mark it **Not a field**.
3. **Outline a field** for each one Ingabe missed.
4. Open **Answers** again: sizes and counts follow what you said. A plot whose line moved is counted again, which can take a few minutes.

### Check a district or sector
1. Ask: *"Show me Gatsibo"*.
2. Ask: *"How green is Gatsibo right now, and which sectors are lowest?"*
3. Ask: *"Is Gatsibo in drought, and will it rain next week?"*

### Insurance review
1. Ask: *"Situation report for maize in Bugesera, for an insurer"*.
2. Ask: *"How reliable is the rainfall record there?"*
3. Ask: *"Compare Bugesera's sectors"* to see which are worst affected.

### Build your team's memory
1. **Layers** → **Add a photo or file** → **Add a document for Sage** for policies, field reports and guides.
2. Ask Sage questions that use them: *"What does our maize policy say about dry spells?"*
3. Record events as they happen: *"Note that Kabeza was replanted on 3 October"*.

---

## 19. Troubleshooting

| Problem | What to do |
|---------|-----------|
| Map is blank after signing in | Wait a few seconds, then refresh the page |
| Upload fails | Check the file type ([Section 5](#5-adding-data)); Shapefiles must be zipped; files must be under 5 GB |
| "Nothing on this map yet." | **Layers** → **Add a photo or file**, or ask Sage to show a place |
| "No connection" | Check your internet connection. The map goes on by itself when it returns. |
| "Fields stopped working", or another part | Click **Load it again**. The rest of the map still works, and Ingabe was told what went wrong. |
| "This browser can't draw the map" | Turn on graphics acceleration in the browser's settings, or use another browser |
| Sage does not answer | Check your internet connection, then refresh the page |
| "Sign in to continue" | Your session expired; click **Sign in** |
| Sage says the data is not available | Some data has gaps or is not updated yet; ask for the date of the latest data or a nearby place or time |

---

## 20. Glossary

| Term | Meaning |
|------|---------|
| **Background** | The picture under your layers (satellite, streets or terrain) |
| **Brain** | Ingabe's store of your team's knowledge and documents |
| **DEM / DSM** | Elevation models of the ground / surface |
| **GeoTIFF** | An image file that knows where on Earth it belongs |
| **GRVI** | A greenness index from ordinary colour photos (not NDVI) |
| **Layer** | One thing on the map: a photo, a set of shapes or points |
| **Plot / field** | A plot is a piece of land Ingabe found on the photo; a field is one a person outlined |
| **NDVI** | Normalized Difference Vegetation Index: how green the land is, from 0 (bare soil) to 1 (thick plants) |
| **Orthophoto** | A drone image corrected so it lines up with the map |
| **Season A / B** | Rwanda's two main growing seasons (from mid-September and mid-February) |
| **Sentinel-1 / Sentinel-2** | European satellites for radar / optical images |
| **SPI** | Standardized Precipitation Index: how unusual the rainfall is |
| **VCI** | Vegetation Condition Index: this season's vegetation against past years |

---

*Ingabe is developed by NozaLabs.*
