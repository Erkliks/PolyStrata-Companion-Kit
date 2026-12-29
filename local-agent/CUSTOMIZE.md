# Personalize Local Agent

Start Local Agent once. It creates two editable files beside this guide in custom/. The starter edition includes both files. Skip overwriting them if already customized. Later updates omit both files. Extract future ZIPs over your existing installation, keeping this folder. Reload the tab after saving changes. Your personal code runs with access to your chat and agent, so use only trusted JavaScript.

If you already edited an older index.html or index-rtx.html, save a copy **before the first update**. Move your styling and scripts into the two files below. The updater cannot translate previous edits automatically.

## custom/theme.css

Loaded after the built-in stylesheet. Example:

    :root {
      --accent: #61d6bb;
      --bg: #10191c;
    }
    [data-agent-card="assistant"] .msg-body { line-height: 1.8; }
    [data-agent-card="tool"] { border-left: 3px solid var(--accent); }

## custom/extensions.js

An ES module loaded before initial chat rendering. API version 1 provides these hooks:

    LocalAgent.on("ready", () => {
      LocalAgent.addButton("Focus", () => {
        document.getElementById("user-input").focus();
        LocalAgent.toast("Ready to type");
      });
    });

    LocalAgent.on("card", ({kind, element, name, ok}) => {
      if (kind === "tool" && !ok) {
        element.style.borderColor = "#e88757";
        element.title = name + " needs attention";
      }
    });

    LocalAgent.on("step", ev => {
      if (ev.type === "prefill") document.title = ev.pps + " pp/s";
      if (ev.type === "run_done") document.title = "Local Agent";
    });

Use one callback per feature. Calling the function returned by LocalAgent.on removes that listener. The card hook runs for user, assistant and tool cards, including on redraw and after reload. It receives a DOM element to customize. Use textContent for message text. Keep existing controls and their event handlers intact. The step hook sees streamed events, including replay when reconnecting. Avoid triggering actions from replayed events. The ready hook runs after initialization. Keep module startup short and avoid waiting for ready at module top level.

If a change breaks the UI, append /?stock=1 to the server origin, e.g. http://127.0.0.1:8780/?stock=1. The default UI skips both custom files. Fix or rename the problem file and reload the normal URL.

## Files replaced during updates

index.html, core.js, components.js, style.css, the legacy index-rtx.html marker, Python files, launchers and this guide belong to the distribution. The active server selects the default thinking mode and temperature. Keep the complete update together. Restart Local Agent after updating Python. Do not edit the installed distribution files for personal themes.

