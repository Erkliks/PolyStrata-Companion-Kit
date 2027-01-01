# Local Agent for Linux and Windows

Extract into a writable folder. Open a terminal in local-agent. Use Python 3.10+ and a recent llama.cpp build with llama-server or a running PolyStrata server. The first run uses your existing Python packages (requests, Pillow and pypdfium2) when available. Otherwise the launcher uses a local virtual environment and pip. On Arch you can install python and python-requests with pacman first.

## Arch Linux and other Linux distributions

If llama-server is already running on localhost port 8080, run

    bash start_agent.sh

To start llama-server in CPU mode with a local GGUF, run

    bash start_agent.sh --model "$HOME/Models/my-model.gguf" --ctx 8192

Substitute your file path. For a split model use the first shard. If needed, append --server "/path/to/llama-server". This starts one CPU slot. Choose a context that fits available RAM. No model or inference engine is downloaded. Use an instruction model with a tool-capable chat template.

For an existing PolyStrata server, run

    bash start_agent.sh --backend polystrata --api http://127.0.0.1:8080/v1

For PolyStrata disk snapshots set COMPANION_SLOT_DIR to the same absolute directory as the server's slot cache before launching. Example (adjust to match your installation)

    export COMPANION_SLOT_DIR="$HOME/PolyStrata/slot_cache"

## Windows

The Companion Kit's Start_PolyStrata.bat remains the normal Windows installer and launcher for PolyStrata. For an existing llama-server use Start_Portable_Agent.bat. To launch a local CPU model from PowerShell, run

    .\Start_Portable_Agent.bat --model "D:\Models\my-model.gguf" --server "D:\llama.cpp\llama-server.exe"

To connect to an existing Windows PolyStrata server, run

    .\Start_Portable_Agent.bat --backend polystrata

## Shared settings

For an existing server on a different port, append --api http://127.0.0.1:8000/v1 with the right port. Use the model tab to select a backend, ping the server and choose a model. Portable launches default to llama.cpp. Use --backend polystrata on each portable launch for PolyStrata. The agent listens on http://127.0.0.1:8780 and keeps its portable preferences in agent_portable.json. Only run one copy per folder. Ctrl+C stops the agent and a server launched with --model. Independently launched servers stay running.

Select a project workspace before sending a task. Keep approval prompts enabled for commands. Commands run under your account with Bash on Linux or Windows PowerShell on Windows. The workspace is not an OS sandbox.

JSON chat history works with both backends. PolyStrata KV snapshots are hidden for llama.cpp. Native server prompt caching is managed by llama-server. Thinking options depend on the model template. llama.cpp receives the on/off template hint without PolyStrata effort and budget fields. For context detection enable /slots or /props. If neither reports a limit the agent assumes 8192 tokens for llama.cpp unless COMPANION_CONTEXT is set.

The live meter shows average new prompt tokens per second and percent processed, excluding cache hits. Short prompts or older servers may skip live progress. After a step, ≈ marks an estimate from uncached tokens and time to first output. If neither measurement is available, no rate is shown.


## Personal UI

See CUSTOMIZE.md. After first launch edit custom/theme.css and custom/extensions.js. Keep this folder when extracting updates.

## PDFs

Drop a PDF or use Attach. The browser uses bundled Mozilla PDF.js 6.5.438 locally. Choose a PDF page range, then select Auto, Text only, every page image, or specify image pages such as 3, 5-7. Auto detects embedded images, low-text pages and many vector drawings. It may miss formulas or include decorative artwork. Page numbers start at the first page of the file. The confirmation shows the whole prompt count. Images use a 512-token estimate per page image, which can differ by backend. For scanned material use a vision-capable model or OCR first. Select smaller ranges for large books. Limits are 128 MiB input, 3000 pages, 12 million extracted characters and 224 MiB of encoded PDF images per turn by default.

Model & KV → PDF & vision limits saves per-user preferences in ~/.polystrata-limits.json. Default PDF input is 128 MiB per file. Updated local PolyStrata reads the total HTTP body limit (256 MiB including history) per request and vision.max_tokens (512 per image) on startup. Saved values override STRATA_MAX_BODY_MIB and the vision preset. Restart both services after installation and restart PolyStrata after changing vision tokens. Estimates use the saved budget. External servers and llama.cpp have independent limits. Large values do not guarantee sufficient memory or context.

The original file stays in the browser. Selected text and rendered page images become part of the chat and go to the configured model server. As with other attachments, review any proposed commands before approval.
