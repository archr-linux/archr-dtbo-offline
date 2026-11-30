# ArchR offline overlay generator

Ready-made executables of the overlay generator of
[arch-r.io/overlay-generator](https://arch-r.io/overlay-generator/), for
people who cannot use the website. No Python needed: download the file for
your computer from the [releases](https://github.com/archr-linux/archr-dtbo-offline/releases), double-click
it and answer the questions.

This repository is generated. `src/` is the `archr-dtbo-offline/` folder of
[archr-dtbo-offline.zip](https://arch-r.io/archr-dtbo-offline.zip), the same
`archr_dtbo.py` the website runs, and every tag is built and tested by
`.github/workflows/build.yml` with PyInstaller on Windows, Linux and macOS.
Changes go to the website, never here.
