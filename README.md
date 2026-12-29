# PolyStrata Companion Kit v1.1.0

Independent Windows x64 launcher for PolyStrata and Local Agent Studio. [Download v1.1.0 for Windows](https://github.com/Erkliks/PolyStrata-Companion-Kit/releases/download/v1.1.0/PolyStrata-Companion-Kit-v1.1.0.zip). See [START_HERE.txt](START_HERE.txt) for hardware profiles, download sizes and startup options.

## First launch

1. Extract the entire release ZIP, including its **PolyStrata-Companion-Kit** directory. If you extract into Downloads, open that directory. If the directory already exists, extract to a fresh location to avoid merging installations.
2. Before first launch, move the entire folder to a writable SSD location with at least 45 GB free. The kit runs in place. If you keep it in Downloads, a Downloads cleanup could remove your installation and saved chats.
3. Run **Start_PolyStrata.bat**. You can run it with --check-only to inspect prerequisites. Setup may offer driver and Python installation. The launcher obtains the runtime and model separately.
4. Open http://127.0.0.1:8780/ and pick your project under Files. After restarting the agent, reload old tabs.

## Upgrading an existing Companion Kit

1. Close the agent and model server. Back up changes to stock files, especially custom edits made directly in index.html, core.js or server.py.
2. Download [Update_Companion.bat](https://github.com/Erkliks/PolyStrata-Companion-Kit/releases/download/v1.1.0/Update_Companion.bat) into the same dedicated folder as Start_PolyStrata.bat. The standalone updater needs Python 3.10 or later. It supports v1.0.0 and complete pre-release kits with the same layout. For a standalone agent, a custom installation split across folders, or an installation mixed into Downloads, use a fresh kit folder.
3. Double-click the update BAT, check the version and press Y. Relaunch the normal BAT and reload the browser tab. Personal files under local-agent/custom, settings, conversations, caches, downloaded models and installed runtimes stay in place. The update replaces stock files and leaves obsolete files alone.

Normal startup checks GitHub's latest stable kit release. GitHub receives a standard HTTPS request. Enter skips, D disables future checks, and Y downloads the ZIP. A failed network check continues startup. For a manual check, run the standalone BAT or run python -I updater.py in the installation. Running the manual check when up to date offers to re-enable checks. Git checkouts use Git instead.

This release pins PolyStrata v0.2.20-poly.16. An engine release on its own does not trigger a kit update. GitHub's release SHA-256 and the included file manifest are checked before installation. Trust depends on the GitHub repository and maintainers. Changed files are backed up in .kit-updates. Failed file replacements trigger rollback. If power is lost, rerun the standalone BAT to recover before launching. The updater does not erase backups or reinstall an older release after a runtime failure.

## Your data

New projects start in **%USERPROFILE%\PolyStrata Projects\Default**. Each chat can use a different project. Choose a narrow project directory. Keep code, documents and other work you want to retain outside the install tree.

The installation holds models, local-agent/chats, settings, custom UI scripts, slot_cache and pin_cache. Back up these files before replacing or removing the kit. The PDF and vision preferences are per user in ~/.polystrata-limits.json. Never upload a used installation as source code.

## Access and approvals

Local Agent checks browser origin and a per-launch session header. Keep both services bound to loopback. The model endpoint on port 8080 has no API key. Other software running with your account can access local services. Only load trusted custom extensions. The workspace limits file tools. Shell commands run with your account permissions and can access other folders. Keep approval prompts enabled, especially for unfamiliar projects and documents. Web tools or a remote model endpoint may send information off the machine.

See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream credits.
