# PolyStrata Companion Kit v1.2.8

Independent Windows x64 launcher for PolyStrata and Local Agent Studio. [Download v1.2.8 for Windows](https://github.com/Erkliks/PolyStrata-Companion-Kit/releases/download/v1.2.8/PolyStrata-Companion-Kit-v1.2.8.zip). See [START_HERE.txt](START_HERE.txt) for hardware profiles, download sizes and startup options.

## New in 1.2.8

Drop DOCX, XLSX and PPTX files into Local Agent or use the paperclip. Choose paragraphs, worksheet rows or slides, preview embedded pictures, or select text only. The prompt count includes chat history and tools. Image costs are estimates.

The browser sends the file to the local agent for extraction when you attach it or change the selection. Only selected content enters the chat. Each Office file can be up to 128 MiB. Large files start with the first 80 paragraphs, 100 rows or 8 slides. Expand or adjust the range before sending. No new runtime dependencies or engine changes.

## New in 1.2.7

Ask Local Agent to read a local DOCX, XLSX or PPTX by path with view_document. It reads Word body paragraphs and tables, Excel cells and formulas by sheet, and PowerPoint slide text in presentation order. Embedded raster pictures appear as labeled previews in the chat and go to the active vision model. Use text mode to skip pictures.

Select a range of paragraphs, rows or slides and request more as needed. Each call includes up to eight pictures. External links are ignored. Charts, vector art, exact page layout and formula recalculation are outside this reader's scope. No new runtime dependencies or engine changes.

## New in 1.2.6

Ask Local Agent to read a PDF by path without attaching it. The view_pdf tool returns page numbers and selectable text. Auto mode adds page previews for graphics and scans through the active vision model. Text mode skips vision. All mode renders every selected page.

Calls default to four pages and accept up to eight at once. Request further ranges for long documents. Workspace permissions and PDF size limits apply. The first launch may need internet to install pypdfium2. No engine changes.

## New in 1.2.5

Local Agent can now inspect up to eight local images per view_image call through the active vision model. Expand the tool result to see the saved previews. Workspace permissions apply. No separate model server is needed.

PNG, JPEG, WebP, GIF and BMP are supported (first frame, up to 32 MiB and 40 megapixels per file). Images are resized to fit 1536 pixels per side and saved with the chat. Standalone Local Agent users need Pillow.

## New in 1.2.4

The launcher checks the latest stable upstream Windows release and verifies its archive digest, layout and startup before selecting a newer runtime. It falls back to the last verified installation or poly.19 when the release is unavailable or incompatible. Disabling update checks skips discovery. Existing runtime folders remain available.

GTX 16 owners can decline the optional DP4A build. DP4A packs four INT8 products into one instruction for an estimated 1.5-4x prompt throughput. Pascal requires a separate compatibility build.

## Chat improvements in 1.2.3

Local Agent opens the latest 20 turns. Scroll up for earlier turns in groups of 20, or use **Jump to latest** to return. Expanding completed steps and previous conversations loads their details. Images load near the viewport. New replies keep earlier cards in place.

The sidebar builds a small .summary index beside each chat on first use. It contains a short preview and metadata. The original JSON remains authoritative. Opening a chat for the first time still reads its JSON on the server. Paging only affects the display. Model context, compaction, KV saves and full exports still use the conversation on disk.

## Hardware selection (1.2.2)

The launcher selects a runtime, model quant and context menu using the GPU series, architecture, dedicated VRAM and physically installed RAM. Shared GPU memory is excluded. It uses firmware or the installed memory modules to measure RAM.

- NVIDIA Pascal SM61, GTX 16 and RTX 20, 30, 40 and 50 families. RTX 30 and 40 use NVFP4 KV, including the 4 and 6 GB RTX 3050. Other families use Q8_0.
- AMD discrete Radeon RDNA 2 (gfx1030/31/32), RDNA 3 (gfx1100/01/02) and RDNA 4 (gfx1200/01) use Q8_0. HIP checks the architecture before model setup.
- IQ2_S below 8 GB VRAM, and on 8–11 GB cards paired with under 12 GB RAM. IQ3_XXS otherwise. No larger model is installed automatically.
- The [preset table](START_HERE.txt) shows where 96K is offered. Press Enter for the default. Use a named context such as 256k for shortcuts because menu numbers vary.

These are proposed capacity tiers. Small GPUs, low-RAM machines and the largest contexts may exhaust memory or page heavily. Model inference was tested on a GTX 1650 4 GB with 16 GB of RAM. Other device combinations were simulated. Pascal and RDNA 2/4 are experimental.

## First launch

1. Extract the entire release ZIP, including its **PolyStrata-Companion-Kit** directory. If you extract into Downloads, open that directory. If the directory already exists, extract to a fresh location to avoid merging installations.
2. Before first launch, move the entire folder to a writable SSD location with at least 45 GB free. The kit runs in place. If you keep it in Downloads, a Downloads cleanup could remove your installation and saved chats.
3. Run **Start_PolyStrata.bat**. You can run it with --check-only to inspect prerequisites. Setup may offer driver and Python installation. The launcher obtains the runtime and model separately.
4. Open http://127.0.0.1:8780/ and pick your project under Files. After restarting the agent, reload old tabs.

## Windows engines

RTX 20–50 and RDNA 2–4 use the official engines automatically, including both staged KV fixes. Only the two GTX exceptions from the [community builds](https://github.com/Erkliks/PolyStrata/releases/tag/v0.2.20-poly.18-gtx.1) are opt-in. The launcher checks the selected binary against profiles/hardware-assets.json. GTX 16 uses the custom DP4A path only after opting in.

Pascal SM61 requires the experimental community engine with CUDA 12.9. Declining stops before downloading the runtime or model. GTX 16 users can choose the official engine by pressing Enter or N, or by running **Start_PolyStrata.bat --stock**. Failed community downloads and startup checks fall back to stock when available.

Run **Enable_Custom_Engine.bat** with the services stopped to reconsider. The helper removes itself after successful installation. Relaunch **Start_PolyStrata.bat**.

Startup compares enabled engines with the release inventory. It also checks the pinned fork release for newer matching -r2.exe, -r3.exe and subsequent revisions, requests confirmation and verifies the asset size and GitHub SHA-256. Disabling startup checks disables these additional online checks. Each user downloads just the selected build.

## Local Agent context

New configurations default to 85% auto-compaction. Existing preferences are preserved. Earlier compaction may occur to reserve room for thinking and answers. PolyStrata counts the conversation using the OpenAI chat template and includes saved reasoning. Running counts update during generation. Images and fallback counts remain estimates. An overflow can trigger one automatic compaction and inference retry when enabled.

Compaction retains previous messages inside the saved chat and JSON exports. Expand Previous conversation to inspect them. Summaries and new turns form the active model context. Large chats take more disk space and may still hit request limits. Treat exports as private, including earlier conversations and attachments. Messages removed before this update cannot be recovered by installing it.

## Upgrading an existing Companion Kit

From v1.1.0 onward, accept the update when the launcher offers it. Close any running services first. For a complete pre-GitHub Companion Kit, place [updater.py](https://raw.githubusercontent.com/Erkliks/PolyStrata-Companion-Kit/main/updater.py) beside Start_PolyStrata.bat, close both services and run `python -I updater.py`. The updater preserves local-agent/custom/ and replaces stock UI files. If the kit is incomplete, extract the full release ZIP into a fresh folder. Keep your old folder until you have checked your projects, settings and saves. Existing compatible model files can be reused.

Normal startup checks GitHub's latest stable kit release. GitHub receives a standard HTTPS request. Enter skips, D disables future checks, and Y downloads the ZIP. A failed network check continues startup. For a manual check, run `python -I updater.py` in the installation. Running the manual check when up to date offers to re-enable checks. Git checkouts use Git instead.

The official fallback is v0.2.20-poly.19. The Pascal and optional GTX 16 builds remain on poly.18. GitHub's release SHA-256 and the included file manifest are checked before installation. Trust depends on the GitHub repository and maintainers. Changed files are backed up in .kit-updates. Failed file replacements trigger rollback. If power is lost, run `python -I updater.py` to recover before launching. The updater does not erase backups or reinstall an older release after a runtime failure.

## Your data

New projects start in **%USERPROFILE%\PolyStrata Projects\Default**. Each chat can use a different project. Choose a narrow project directory. Keep code, documents and other work you want to retain outside the install tree.

The installation holds models, local-agent/chats, settings, custom UI scripts, slot_cache and pin_cache. Back up these files before replacing or removing the kit. The PDF and vision preferences are per user in ~/.polystrata-limits.json. Never upload a used installation as source code.

## Access and approvals

Local Agent checks browser origin and a per-launch session header. Keep both services bound to loopback. The model endpoint on port 8080 has no API key. Other software running with your account can access local services. Only load trusted custom extensions. The workspace limits file tools. Shell commands run with your account permissions and can access other folders. Keep approval prompts enabled, especially for unfamiliar projects and documents. Web tools or a remote model endpoint may send information off the machine.

See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream credits.
