# modelSpell

Try language models in a local browser UI or call them from Python. Connect to LM Studio, OpenRouter or an OpenAI-compatible server.

## Table of contents

- [Installation](#installation)
  - [Release ZIP](#1-release-zip)
  - [Latest development wheel](#2-latest-development-wheel)
  - [Local install in .venv](#3-local-install-in-venv)
- [Open the UI](#open-the-ui)
- [Developer documentation](#developer-documentation)
- [License](#license)

## Installation

Use Python 3.10 or newer. Choose **one** method:

| Method | Best for | Browser UI |
| --- | --- | --- |
| Release ZIP | Trying the latest release without installing a package | Yes |
| Development wheel | Using the latest `devel` library in Python | No |
| Local `.venv` | Keeping a source install and its dependencies separate | Yes |

### 1. Release ZIP

1. Download **Source code (zip)** from the [latest release](https://github.com/alexchwong/modelSpell/releases/latest).
2. Extract the ZIP and open a terminal in the folder containing `ui` and `modelspell`.
3. [Open the UI](#open-the-ui). No pip install is needed for API-key access.

**Uninstall:** Stop the UI and delete the extracted folder. This does not remove saved settings or credentials. Sign out first if you want to remove a saved login.

### 2. Latest development wheel

In your project's active Python environment, run:

```sh
python -m pip install --force-reinstall --no-cache-dir https://github.com/alexchwong/modelSpell/archive/refs/heads/devel.zip
```

Pip builds and installs a library-only wheel from the current `devel` branch. Repeat to update, even if the version number hasn't changed.

**Uninstall** in the same environment:

```sh
python -m pip uninstall modelSpell
```

### 3. Local install in .venv

From an extracted release or repository checkout, create a virtual environment:

```sh
python -m venv .venv
```

Activate it each time you open a terminal in that folder:

- macOS or Linux: `source .venv/bin/activate`
- Windows PowerShell: `.\.venv\Scripts\Activate.ps1`

Install once with the environment active:

```sh
python -m pip install .
```

For ChatGPT subscription sign-in, use `python -m pip install ".[chatgpt]"` instead with a version that supports it. API keys don't need this extra.

## Open the UI

For the **ZIP**, run this from the extracted folder. For **.venv**, activate it first and run from the source folder. The **wheel alone** has no UI; use the ZIP instead.

```sh
python -m ui
```

If the browser doesn't open, copy the full local URL from the terminal into your browser. Keep that URL private. Leave the terminal open while using the UI and press `Ctrl+C` to stop it.

## Developer documentation

- [Python API reference](https://github.com/alexchwong/modelSpell/blob/devel/docs/api.md)
- [Integrate modelSpell into an application](https://github.com/alexchwong/modelSpell/blob/devel/docs/dependency_integration.md)
- [Development, testing and releases](https://github.com/alexchwong/modelSpell/blob/devel/DEVEL.md)

## License

[MIT](https://github.com/alexchwong/modelSpell/blob/devel/LICENSE)
