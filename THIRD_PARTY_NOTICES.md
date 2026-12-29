# Third-party notices

This independent distribution includes modified PolyStrata components from [v0.2.20-poly.16](https://github.com/simplexai-labs/PolyStrata/tree/v0.2.20-poly.16). Changes include local vision preferences, progress messages, reasoning-aware counting and console timestamps.

Optional executable assets use the [custom hardware source](https://github.com/Erkliks/PolyStrata/tree/v0.2.20-poly.18-kit.1), based on upstream 1d358f5cc985e559ff9ec0517c23836cb659e4a5. They include staged KV fixes and hardware-specific kernels. Local diagnostic build paths were normalized for distribution. Keep the included license notices with the binaries.

- PolyStrata and Strata — [MIT notice](licenses/PolyStrata-LICENSE.txt).
- ggml — [MIT notice](licenses/ggml-LICENSE.txt).
- Outfit fonts — [SIL Open Font License](app/serve/web/fonts/OFL.txt).
- DFlash data — [notice](app/data/dflash2-tuned/NOTICE.md) and [license](app/data/dflash2-tuned/LICENSE).
- Mozilla PDF.js 6.5.438 — [Apache 2.0](local-agent/pdfjs/LICENSE). Additional notices accompany its standard fonts, cmaps, iccs and wasm components.

The upstream licenses apply to their respective components. This package does not include Qwen model weights or the unused experimental Qwen3.8 speed projection. Model files, vision projector, GPU runtime libraries and Python packages obtained during setup have separate terms. See weights.py, runtime.py and requirements-companion.txt for the download sources and dependencies. See [upstream licensing notes](https://github.com/simplexai-labs/PolyStrata/blob/v0.2.20-poly.16/docs/HOW_IT_WORKS.md#license).
