AI Workbench
============

1. Install Python 3.12 from https://www.python.org/downloads/ if you do not
   have Python 3.11 or newer.
2. Extract the whole zip to a folder with a short path, such as C:\AIWorkbench.
3. Double-click start.cmd. The first start installs the app and needs internet.
4. Open the address shown in the window.

API keys: after the first start, open the .env file in this folder, add your
keys, then restart. Ollama models run without a key.

stage.json shows which version and stage this is. Sandbox and staging builds
keep their own data, so they never touch the data of the prod version.

Optional: to run the tests of generated Python projects, install Docker Desktop
and run these once in this folder. The second one is for web apps, which are
tested in a real browser. Together they need about 2 GB of disk space:

  docker build --tag ai-workbench-python-sandbox:1 sandbox
  docker build --tag ai-workbench-web-sandbox:1 sandbox/web
