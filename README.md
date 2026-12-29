# PolyStrata Companion Kit v1.2.0

Independent Windows x64 launcher for PolyStrata and Local Agent Studio. [Download v1.2.0 for Windows](https://github.com/Erkliks/PolyStrata-Companion-Kit/releases/download/v1.2.0/PolyStrata-Companion-Kit-v1.2.0.zip). See [START_HERE.txt](START_HERE.txt) for hardware profiles, download sizes and startup options.

## First launch

1. Extract the entire release ZIP, including its **PolyStrata-Companion-Kit** directory. If you extract into Downloads, open that directory. If the directory already exists, extract to a fresh location to avoid merging installations.
2. Before first launch, move the entire folder to a writable SSD location with at least 45 GB free. The kit runs in place. If you keep it in Downloads, a Downloads cleanup could remove your installation and saved chats.
3. Run **Start_PolyStrata.bat**. You can run it with --check-only to inspect prerequisites. Setup may offer driver and Python installation. The launcher obtains the runtime and model separately.
4. Open http://127.0.0.1:8780/ and pick your project under Files. After restarting the agent, reload old tabs.

## Optional Windows engines

Press Enter or N for the stock engine. Run **Enable_Custom_Engine.bat** later with the services stopped to reconsider. It removes itself after successful installation. Relaunch **Start_PolyStrata.bat**. Use **Start_PolyStrata.bat --stock** to switch back. Stock and custom engines use separate paths. A failed download, integrity check, probe or model-server startup falls back to stock when available.

The six optional [builds](https://github.com/Erkliks/PolyStrata/tree/2f87c51671682df1e887f1434724e72ccac296fe) target the existing GTX 1650 (DP4A), RTX 20 (SM75), RTX 30 (SM86), RTX 40 (SM89), RTX 5060 Ti 16 GB (SM120) and RX 7600 (GFX1102) profiles. The launcher checks both name and architecture. The GTX build enables DP4A at compile time. Declining it selects the official binary without adding --prompt-int8. Only GTX 1650 inference was tested for this release. See profiles/hardware-assets.json for initial SHA-256 values.

Startup compares enabled engines with the release inventory. It also checks this kit release for newer matching -r2.exe, -r3.exe and subsequent revisions, requests confirmation and verifies the asset size and GitHub SHA-256. Disabling startup checks disables these additional online checks. Each user downloads just the selected build (about 37–131 MiB).

## Local Agent context

New configurations default to 85% auto-compaction. Existing preferences are preserved. Earlier compaction may occur to reserve room for thinking and answers. PolyStrata counts the conversation using the OpenAI chat template and includes saved reasoning. Running counts update during generation. Images and fallback counts remain estimates. An overflow can trigger one automatic compaction and inference retry when enabled.

Compaction retains previous messages inside the saved chat and JSON exports. Expand Previous conversation to inspect them. Summaries and new turns form the active model context. Large chats take more disk space and may still hit request limits. Treat exports as private, including earlier conversations and attachments. Messages removed before this update cannot be recovered by installing it.

## Upgrading an existing Companion Kit

From v1.1.0 onward, accept the update when the launcher offers it. Close any running services first. On older versions, back up your installation and extract the full release ZIP into a fresh folder. Keep your old folder until you have checked your projects, settings and saves. Existing compatible model files can be reused.

Normal startup checks GitHub's latest stable kit release. GitHub receives a standard HTTPS request. Enter skips, D disables future checks, and Y downloads the ZIP. A failed network check continues startup. For a manual check, run `python -I updater.py` in the installation. Running the manual check when up to date offers to re-enable checks. Git checkouts use Git instead.

This release pins PolyStrata v0.2.20-poly.16. Upstream engine releases do not change this pin. GitHub's release SHA-256 and the included file manifest are checked before installation. Trust depends on the GitHub repository and maintainers. Changed files are backed up in .kit-updates. Failed file replacements trigger rollback. If power is lost, run `python -I updater.py` to recover before launching. The updater does not erase backups or reinstall an older release after a runtime failure.

## Your data

New projects start in **%USERPROFILE%\PolyStrata Projects\Default**. Each chat can use a different project. Choose a narrow project directory. Keep code, documents and other work you want to retain outside the install tree.

The installation holds models, local-agent/chats, settings, custom UI scripts, slot_cache and pin_cache. Back up these files before replacing or removing the kit. The PDF and vision preferences are per user in ~/.polystrata-limits.json. Never upload a used installation as source code.

## Access and approvals

Local Agent checks browser origin and a per-launch session header. Keep both services bound to loopback. The model endpoint on port 8080 has no API key. Other software running with your account can access local services. Only load trusted custom extensions. The workspace limits file tools. Shell commands run with your account permissions and can access other folders. Keep approval prompts enabled, especially for unfamiliar projects and documents. Web tools or a remote model endpoint may send information off the machine.

See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream credits.
