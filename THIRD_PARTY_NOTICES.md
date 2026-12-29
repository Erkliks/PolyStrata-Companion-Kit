# Third-party notices

This independent distribution includes modified PolyStrata components from [v0.2.20-poly.16](https://github.com/simplexai-labs/PolyStrata/tree/v0.2.20-poly.16). Changes include local vision preferences, progress messages and console timestamps.

- PolyStrata and Strata — [MIT notice](licenses/PolyStrata-LICENSE.txt).
- ggml — [MIT notice](licenses/ggml-LICENSE.txt).
- Outfit fonts — [SIL Open Font License](app/serve/web/fonts/OFL.txt).
- DFlash data — [notice](app/data/dflash2-tuned/NOTICE.md) and [license](app/data/dflash2-tuned/LICENSE).
- Mozilla PDF.js 6.5.438 — [Apache 2.0](local-agent/pdfjs/LICENSE). Additional notices accompany its standard fonts, cmaps, iccs and wasm components.

The upstream licenses apply to their respective components. This package does not include Qwen model weights or the unused experimental Qwen3.8 speed projection. Model files, vision projector, GPU runtime libraries and Python packages obtained during setup have separate terms. See weights.py, runtime.py and requirements-companion.txt for the download sources and dependencies. See [upstream licensing notes](https://github.com/simplexai-labs/PolyStrata/blob/v0.2.20-poly.16/docs/HOW_IT_WORKS.md#license).
