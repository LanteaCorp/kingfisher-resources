# Kingfisher brand assets

`generate_assets.py` rebuilds every brand image in the three repos. The bird comes from `Images/Icons/Kingfisher.svg` (source of truth: one open stroked path, 16.9 px round-capped line in a 1080 viewBox). It is rendered with resvg as a stroke; vector outputs carry it as a real stroke with the transform baked into the path data. The navy background is the `NAVY` constant. Stroke weight scales with the bird's displayed height (`STROKE_HEIGHTS` / `STROKE_MULTIPLIERS`: 1.0 at 128 px and up, 1.25 at 64, 1.5 at 32 and below), and bounds, centring and safe-zone fits use the rendered ink. Slot assets take a `disp` parameter (display scale in pt/dp per canvas pixel). The KINGFISHER text is set in `Fonts/Outfit/static/Outfit-SemiBold.ttf`. Outputs keep the file name, pixel size and format of the upstream file they replace, except the files marked `verify=False` in the table.

    python3 -m venv .venv && .venv/bin/pip install Pillow fonttools numpy resvg_py
    .venv/bin/python Images/Scripts/generate_assets.py            # regenerate all targets
    .venv/bin/python Images/Scripts/generate_assets.py --verify   # compare size/format/alpha with git HEAD
    .venv/bin/python Images/Scripts/make_previews.py              # contact sheets into preview/

The `TARGETS` table at the top of the script lists every output and its parameters.

## Startup splash

`generate_splash.py` builds the draw-on startup splash: the bird (the single open path in `Images/Icons/Kingfisher.svg`) is drawn on as one continuous round-capped stroke trimmed to an arc-length fraction of the path, then `KINGFISHER` fades in underneath. One run writes all three outputs from the same geometry:

- `kingfisher-android/android-shared/src/androidMain/res/raw/startup_splash.mp4` (720p30) and `startup_splash_hd.mp4` (1080p60), encoded with `/opt/homebrew/bin/ffmpeg` (libx264)
- `kingfisher-apple/iosApp/iosApp/Components/StartupSplashAnimation.swift`, drawn by `StartupSplashView.swift`
- `preview/splash.mp4` and `preview/splash-strip.png`

      .venv/bin/python Images/Scripts/generate_splash.py                 # bird, then wordmark
      .venv/bin/python Images/Scripts/generate_splash.py --no-wordmark   # bird only, centred

Timing and lockup proportions are the constants near the top of the script. Rebuild the Apple app after re-running it.
