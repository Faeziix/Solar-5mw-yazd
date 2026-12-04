# Kavir 5 MW site

A local website with two pages, both from the same design model: the plant in 3D (`index.html`) and the drawing set (`drawings.html`), with sheet images and the PDF, DWG and DXF files.
three.js and the fonts are installed locally, so it loads without any CDN.

Live: https://solar-5mw-yazd.vercel.app (Vercel project `solar-5mw-yazd` on the personal account, root directory `web`). Every push to `main` on GitHub redeploys it.

```sh
cd web
bun install          # once
bun run scene        # rerun the design model and export public/scene.json
bun run drawings     # copy out/ PDFs, DWG, DXF and render sheet images (after cad/build.py)
bun run sync         # both of the above
bun run dev          # dev server, http://localhost:5180
bun run start        # minified build + preview server, http://localhost:4180
```

Both servers also listen on the LAN, so another machine can open `http://<this-machine-ip>:5180`.

- `src/drawings.js`, `src/drawings.css`: the drawing-set page; `src/nav.css` is the shared menu.
- `public/sheets/`, `public/files/`: written by `scripts/sync-drawings.sh`. Do not edit by hand.
- `src/main.js`: the scene (modules, frames, posts, inverters, skids, cables), sun clock, picking.
- `public/scene.json`: written by `viewer/export_scene.py` from `out/model.json`. Do not edit by hand.
- URL hashes `#site`, `#block`, `#rows`, `#top` open a camera view directly.
