# PolyStrata Companion Kit v1.0.0

Independent Windows x64 launcher for PolyStrata and Local Agent Studio. [Download v1.0.0 for Windows](https://github.com/Erkliks/PolyStrata-Companion-Kit/releases/download/v1.0.0/PolyStrata-Companion-Kit-v1.0.0.zip). See [START_HERE.txt](START_HERE.txt) for hardware profiles, download sizes and startup options.

## First launch

1. Extract the entire release ZIP, including its **PolyStrata-Companion-Kit** directory. If you extract into Downloads, open that directory. If the directory already exists, extract to a fresh location to avoid merging installations.
2. Before first launch, move the entire folder to a writable SSD location with at least 45 GB free. The kit runs in place. If you keep it in Downloads, a Downloads cleanup could remove your installation and saved chats.
3. Run **Start_PolyStrata.bat**. You can run it with --check-only to inspect prerequisites. Setup may offer driver and Python installation. The launcher obtains the runtime and model separately.
4. Open http://127.0.0.1:8780/ and pick your project under Files. After restarting the agent, reload old tabs.

## Your data

New projects start in **%USERPROFILE%\PolyStrata Projects\Default**. Each chat can use a different project. Choose a narrow project directory. Keep code, documents and other work you want to retain outside the install tree.

The installation holds models, local-agent/chats, settings, custom UI scripts, slot_cache and pin_cache. Back up these files before replacing or removing the kit. The PDF and vision preferences are per user in ~/.polystrata-limits.json. Never upload a used installation as source code.

## Access and approvals

Local Agent checks browser origin and a per-launch session header. Keep both services bound to loopback. The model endpoint on port 8080 has no API key. Other software running with your account can access local services. Only load trusted custom extensions. The workspace limits file tools. Shell commands run with your account permissions and can access other folders. Keep approval prompts enabled, especially for unfamiliar projects and documents. Web tools or a remote model endpoint may send information off the machine.

See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream credits.
