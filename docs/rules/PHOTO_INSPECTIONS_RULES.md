# Photo inspections: rules

Owner: `src/services/photo_inspections.py` (CODING_STANDARDS.md, H1). Upload wiring: `src/upload/registry.py`
(`handler_for`) and `src/upload/handlers/photo_set_handler.py`. Viewing a photo: `GET /api/layer/{layer_id}/photos/{sha256}`
in `src/routes/layer_router.py`. Switch: `PHOTO_INSPECTIONS` (off by default; read only by `photo_inspections.enabled()`).

## What becomes a photo inspection

- A ZIP with at least one photo (`.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, any case) and no `.shp` file. A zipped shapefile keeps the
  vector path exactly. Other files in the ZIP (flight logs, videos) are not unpacked and not part of the inspection.
  macOS metadata (`__MACOSX/`, `._name`) is never a photo.
- A single JPG/PNG that GDAL cannot place on the map (`gdalinfo` gives no `wgs84Extent` and no coordinate system)
  becomes a 1-photo inspection. So does a single HEIC, without asking GDAL.
- **HEIC** (how iPhones save a photo) is kept as a JPEG, since most browsers cannot show a HEIC: owner
  `src/services/heic_photos.py`. The JPEG (quality 95, upright) holds the HEIC's EXIF, colours and XMP, so its place, time
  and phone are read as from any photo; the HEIC itself is not kept. The photo keeps its own name (`IMG_0001.HEIC`). A HEIC
  is told by its first bytes, not its name: one called `.jpg` is one too, and a JPEG called `.heic` is kept as it came.
  Each is opened in a process of its own that is given none of the app's settings (no key, no password), is stopped after
  30 s and is the first to go when memory is short; two at a time in one worker of the app. libheif, which reads it, has
  had holes made for harmful files: `pillow-heif` 1.9.0 is the first with libheif 1.23.7, whose release notes rate fourteen of
  its fixes high. Look there before pinning another version.
- **Take a photo** (`frontendts/src/components/TakePhoto.tsx`): on a phone or tablet a person can take photos in Ingabe. Its
  browser takes the place out of such a photo, so the phone's place is sent with the upload (`taken_here` of
  `upload-complete`: per photo up to 20 places, each with how far off it may be and when). The phone asks its owner first, and
  is asked only while that window is open. Several photos taken in one go are one inspection.
- With the switch off: a ZIP without a shapefile is refused as before (400), and a JPG/PNG with no map position is
  refused with 400 "This photo has no map position..." (it used to become a raster whose bounds were its pixel
  corners, e.g. `[0, 3648, 5472, 0]`, which broke the map style). Georeferenced rasters are unchanged either way.
- 3D models: Ingabe takes 3D only as a point cloud, a LAS or LAZ file (Roger, 2026-10-11). A ZIP that holds a 3D
  model (`model_in`: a file with a `MODEL_EXTENSIONS` extension such as `.fbx`, `.glb`, `.obj`; a ZIP in a `source/`
  folder, as model downloads package one; pictures in a `textures/` folder) and has no photo with a GPS position is
  refused with 400 "This ZIP is a 3D model, not photos: it holds ... Ingabe takes 3D only as a LAS or LAZ point cloud;
  for a photo inspection, upload the photos with their GPS.", naming the file or folder. Only names are read: a ZIP
  inside the ZIP is not opened. With the switch on, a ZIP holding a model and no photo and no shapefile goes to the
  photo path for this message (`is_model_archive`; the vector path refused it too, as "no shapefile"). When a picture
  cannot be read (or none can be unpacked), the same message replaces "<file> could not be read as a photo" only when
  the ZIP has no photo outside a textures folder (`check_unreadable_not_a_model`): a ZIP with a photo anywhere else
  keeps the message naming the file that failed, model files or not. A ZIP whose photos all read, at least one with a
  GPS position, is accepted as before; model files in it are ignored. Nothing about what is accepted changed, and the
  message gives no flight or data-collection instructions. With the switch off, a model ZIP gets the shapefile
  message as before.
- Two or more JPGs or HEICs added together in the browser (chosen, dropped, or a dropped folder) are one inspection: the
  browser sends them as one ZIP named "N photos" (`frontendts/src/lib/photoSet.ts`), whose limits are the ones below.
  The photos are stored, not compressed again, and never read into memory whole. Two photos with the same name (two
  card folders) are both kept. The same photos always make the same ZIP, so an interrupted upload resumes when they
  are added again. Other files added with them upload as themselves.

## Limits (constants in the owner module)

- At most `MAX_PHOTOS` = 1,000 photos and `MAX_UNPACKED_BYTES` = 15 GiB unpacked per inspection, counted by
  `src/upload/archive.extract_zip` on the photos actually written (non-photo entries are not unpacked and do not count).
  Past either limit: 413 with the reason.

## Facts read from each photo

`sha256, filename, width, height, taken_at, lat, lon, altitude_m, relative_altitude_m, gimbal_pitch, gimbal_yaw,
flight_yaw, make, model, orientation, position_error_m, placed_by, phone_placed`.

- Read from the photo itself: EXIF (Pillow, headers only, pixels are never decoded) and the XMP packet as text
  (DJI `drone-dji:RelativeAltitude`, `GimbalPitchDegree`, `GimbalYawDegree`, `FlightYawDegree`; any namespace prefix,
  attribute or element form). No XML parser: no entity expansion, no new dependency. Only the first 256 KiB of the
  packet is searched and a value is at most 64 characters, and both patterns start at a fixed character, so a crafted
  packet (a 1 KB PNG can carry 1,000,000 characters) cannot hold the worker: the regex runs with the GIL held, so a
  thread does not protect the event loop. A value past the first 256 KiB is not read (None).
- The SHA-256 is `stored_files.file_sha256` (one owner for hashing a file).
- Missing is None, never 0. A real 0 (altitude 0 m, pitch 0 degrees) is kept.
- Position: EXIF GPS latitude/longitude with their N/S and E/W references. No position (None) when the coordinates
  or a reference are missing, the receiver marked the fix void (`GPSStatus` = `V`), a value is not finite, or it is
  off the globe. A fix of exactly 0, 0 is kept as a value (it is not treated as missing).
- `position_error_m` is how far off the phone says its position may be (EXIF `GPSHPositioningError`); None when it does
  not say, as with a drone. **An unsure place** (over `SURE_M`, 100 m): a phone's first photo can carry an old position or
  a phone mast's. One said "within 3,781 m" and lay 3.8 km from its farm; the next, 21 seconds later, "within 6 m"
  (2026-12-22). Such a photo is given the place of the surest photo of the same phone (make and model) in the same
  upload, when a person on foot cannot have been more than 100 m from it: its error plus 1.4 m for each second between
  the two (`settle_places`). `placed_by` then names that photo and `position_error_m` is that sum; the original file
  keeps what the phone wrote. With no such photo it stays where it said. The photo's card says both in words, and
  nothing when the phone was sure (`frontendts/src/lib/inspectionPhoto.ts`).
- `phone_placed`: the place is what the phone said beside a photo taken in Ingabe, not what is written in the photo. Of all
  the phone said, the surest counts: how far off it may be, plus 1.4 m for each second between then and the photo. The photo's
  own place stands when it is within 100 m, does not say how sure it is, or is no less sure; a drone's photo never takes the
  place of the person (`_with_phone_place`). Then `settle_places`, as for any photo.
- `altitude_m` is the GPS altitude (negative when `GPSAltitudeRef` says below sea level); `relative_altitude_m` is
  DJI's height above the take-off point.
- `taken_at` is ISO 8601 from `DateTimeOriginal` (else `DateTime`), with `OffsetTimeOriginal` when the camera wrote one;
  an unparseable date is None.
- `width`/`height` are the stored pixel size (EXIF orientation is not applied). `orientation` is the EXIF
  orientation (1-8, None when absent); `upright_size` is (width, height) as the photo is shown, with a quarter turn
  (orientations 5-8) swapping them. Boxes drawn on a photo (the tower work, the example finder) are in these upright
  pixels, as a browser shows the photo and as the finder decodes it.
- **Which way a photo looked** (`view_of`): from DJI's gimbal pitch only. Within `NADIR_WITHIN_DEG` (10 degrees)
  of straight down (-90) it looked straight down (`answer_levels.NADIR`); any other pitch, at an angle (`OBLIQUE`).
  A photo without a gimbal pitch (a phone, another camera) is not known (None), never guessed. The 10 degrees are a
  cut-off set with the towers spec on 2026-10-11, not measured.
- A file with a photo extension that Pillow cannot read fails the upload with 400 naming the file.

## Placement and storage

- At least one photo must have a GPS position, else 400 ("None of the N photos has a GPS position..." or, for one
  photo, "This photo has no map position and no GPS position...").
- Each original is stored once, streamed from disk, at `inspections/<project_id>/<layer_id>/<sha256><ext>` (`ext` the
  original's, lower case; `.jpg` for a HEIC). Every photo's facts, in upload order and also those without a GPS position (which the
  camera points leave out), are kept beside them at `inspections/<project_id>/<layer_id>/facts.json`
  (`save_facts` / `load_facts`; version 1). An inspection uploaded before 2026-10-11 has no facts file:
  `load_facts` says None and the tower work asks for the photos to be uploaded again. Identical photos share one object. On the browser path (`upload-complete`) the uploaded ZIP
  or photo under `uploads/` is deleted once the layer exists (`HandlerResult.keep_uploaded_file = False`); the other
  path never stores it.
- Photos go when their layer does not exist (`photo_inspections.forget_if_unused`, which deletes everything under the
  layer's own prefix only while no `map_layers` row holds that layer id):
  - the layer's row is deleted (layer removal, when no map version shows the layer any more; earlier map versions keep
    the row, and with it the photos, like every other file of the layer);
  - an upload creates no layer after photos were stored (a failure anywhere from storing the originals to committing
    the row): both upload paths call `handler.discard`. A retried upload that fails because the layer already exists
    leaves that layer's photos alone. A storage error while removing is logged; what is left is only storage.
- The layer is a normal vector layer: one Point per photo with a position, properties = the facts + `photo_key`.
  Its metadata holds `{"photo_inspection": {"photos", "with_gps", "on_ground", "without_gps": [filenames], "storage_prefix"}}`. `on_ground`
  counts the photos with neither a drone's height nor its camera angle: with any, the layer shows from the start also on
  top of a drone's map, where the places a drone's own photos were taken from stay off until asked for.
- Camera points are not turned into Brain pages (they are not fields or places).

## Viewing a photo

- Several photos under one tap (two of one plant stand on one spot): the card says "Photo 1 of 2" and steps through them
  in the order they were taken (`photosUnder` in `frontendts/src/lib/tappedFeature.ts`).

- `GET /api/layer/{layer_id}/photos/{sha256}`: view rights on the layer's project (the layer-read dependency
  `get_layer`), `sha256` = 64 lower-case hex characters (else 400), and only a key under the prefix recorded on that
  layer and shaped `<prefix><sha256><photo ext>` is served (another layer's photo is 404). Switch off: 404.

## Sage's close look at a photo taken on the ground

- People are told that Sage looked, and that the photo goes to the AI model behind Sage, outside Ingabe. The model's own
  name is said only in the privacy policy (Roger, 2026-12-22; `close_look.LOOKED_BY`, held by `src/test_one_name.py` and `frontendts/src/lib/oneName.test.ts`).
- Switch `GROUND_LOOK` (off by default; `close_look.ground_enabled()`, which also needs close looks on: `CLOSE_LOOK`
  not `0` and a model key), with `PHOTO_INSPECTIONS`. Off: both routes answer 404.
- Routes, in `src/routes/drone_card_routes.py` (farm projects only: a Telecom Towers project gets 404):
  `GET /api/layer/{layer_id}/photos/{sha256}/close-look` (view rights) says how the look stands, in the words of every
  close look (`FieldLook.state`): `ready` with its note, `working`, `none`, `spent` (the day's money) or `failed` (it was
  asked for and gave no answer: the card says so and offers it again); `POST` (edit rights) asks for it.
- Only a photo taken on the ground: no DJI height above take-off and no gimbal pitch (`photo_inspections.on_ground`).
  A drone still gets 404: its look is the field's. A drone still whose height and gimbal facts were stripped
  (re-saved, or sent through a messenger) is taken for a photo taken on the ground.
- Only a person asking, for one photo, sends it: the photo goes to Claude (`CLOSE_LOOK_MODEL`, default
  `claude-sonnet-5-6` since 2026-12-23), never from background work. The photo is read by `example_finder_pictures.stored_inspection_photo`
  (the layer's own prefix, at most 100 MB, its SHA-256 checked) and sent whole, at most 1,568 px on its long side. A
  kept look is not asked again. The day's cap (`CLOSE_LOOK_DAILY_USD`, $5) is shared with every close look: once it
  is spent the state is `spent` and nothing is sent. At most two ground looks run at once in one app process
  (`close_look.GROUND_AT_ONCE`): each holds a whole decoded photo, and the cap is checked before each call, so at
  most two calls pass it together. A look waits at most 5 minutes for its turn (`GROUND_WAIT_S`) and takes 4 at most
  (`GROUND_LOOK_S`); past that it is `failed`. One kept while another waited for its turn is not asked again.
- The question says where and when, read when the look runs (a database read), not on the tap: the photo's Rwandan
  cell, sector and district (`drone_first_look.place_at`), else its position to about 1 km (2 decimals, never
  closer: the question leaves our server); no position, an impossible one, or 0,0 (what a camera without a fix can
  write) is "an unrecorded place" (`close_look.ground_place`). And its EXIF date, else "no date recorded".
- Kept by layer and photo at `close_look/v1/ground/<layer_id>/<sha256>.json` (method
  `close-look-ground/v1`; a look of another method is not shown).
- Shown (`close_look.ground_note`): the plants it names with their stage ("Looks like" with high confidence, "Maybe"
  with less, "Not known" for what it could not name), what it thinks is wrong with them, weeds, damage, and the signs it
  describes with where, for a person to check. "Sage thinks" is one sentence, the cause of the sign it is surest of
  (`close_look.likely_cause`); with low confidence everywhere it says that it is not sure. Measured on 2026-12-23 on 130
  expert-labelled phone photos of bean leaves: right on 70 of the 72 sick leaves where it named a cause, unsure on 15 of
  87, and a cause on 1 of 43 healthy leaves (`docs/evidence/ground_look_sonnet_2026_12_23/results.md`). Claude Opus 5.5 did
  about as well on the same photos (`docs/evidence/ground_look_cause_2026_12_22/results.md`); the first test, of
  2026-12-19, is in `docs/evidence/ground_look_beans_2026_12_19.md`. Its checks and doubts are kept, not shown. A change of
  the question, the model or the rule needs the test again, on photos it was not made on. Nothing it says
  changes a field's crop. An answer the model did not finish is never kept (`llm_cache.finished_json`).
