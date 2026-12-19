# ShrinkRay

ShrinkRay simplifies repetitive code and gives you a patch to review. Before a cloud worker edits a file, it writes tests against the original code and checks that a new assertion catches a deliberate bug. You can watch each worker in the dashboard and inspect the evidence behind every accepted or rejected change.

Built for Daytona HackSprint Singapore with **Qwen Cloud**, **Nosana** and **Daytona**.

![ShrinkRay's local demo showing three workers, test results and the activity log](docs/monitor.png)

## Try it locally

Use Git and Python 3.11 or newer. The local demo uses built-in refactoring rules and needs no API keys.

```sh
git clone https://github.com/wenlong96/ShrinkRay.git
cd ShrinkRay
python -m shrinkray serve --example posy --max-sandboxes 3 --limit 3 --port 8765
```

Open the [sandbox monitor](http://127.0.0.1:8765/), choose **Up to 3 tasks**, then **Run locally**. Select any worker for the diff, tests and log. The screenshot shows a local run. Cloud runs can select different files and perform additional bug checks.

## Compare the original app with the accepted patch

Posy is a fictional Singapore flower studio. Its dispatch and packing reports contain repeated code. In the live run bundled here, ShrinkRay cut those two modules from **274 to 82 production lines**. All **19 tests** passed. The sales change was rejected because the deliberate bug caused a missing-field error instead of a failed assertion.

Run the comparison to apply [the patch with tests](demo/posy/changes.patch) in a temporary copy. The original and patched reports matched across **1,012 order sets**. This samples behavior and cannot prove equivalence on every input.

```sh
python demo/posy/compare.py
```

To see the apps side by side, run each command in a separate terminal from the project root.

```sh
python examples/posy/app.py --port 8766
python examples/posy/preview.py demo/posy/production.patch --port 8767
```

Compare [original dispatch](http://127.0.0.1:8766/#reports) with [patched dispatch](http://127.0.0.1:8767/#reports) on the same day. Each app has its own sample database. The preview executes the patch locally, so review any new patch before using it.

## Run the cloud workflow

1. Create a virtual environment with `python -m venv .venv`. Activate it with `.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux.
2. Run `python -m pip install -r requirements-daytona.txt`. Copy `.env.example` to `.env` and set `QWEN_API_KEY`, `NOSANA_API_KEY` and `DAYTONA_API_KEY`. Keep the file private.
3. Run `python -m shrinkray nosana-models` and set `SHRINKRAY_NOSANA_MODEL` to an available chat model. Our demo used `qwen/qwen3.8-27b`, `SHRINKRAY_QWEN_MODEL=qwen3.7-plus` and `SHRINKRAY_DAYTONA_API=v0`. The default Daytona API is v2.
4. Stop the local dashboard with Ctrl+C if it is still using port 8765. Start the cloud dashboard.

```sh
python -m shrinkray serve --example posy --cloud --nosana --workers auto --max-sandboxes 3 --limit 6 --port 8765
```

Choose **Run live** in the [monitor](http://127.0.0.1:8765/). Cloud runs use credits and share code with providers. Use only approved projects. Start with one task. The larger run permits up to three task sandbox requests plus one integration sandbox. Retries reuse the task sandbox.

| Component | Responsibility |
| --- | --- |
| Qwen Cloud | Ranks candidate files and recommends parallelism. |
| Nosana | Generates tests, deliberate bugs and shorter implementations. |
| Daytona | Isolates each worker and runs the original and combined test suites in a separate integration sandbox. |
| Local coordinator | Holds credentials, validates edits and exports accepted changes for review. |

**Download patch** includes the accepted code and tests. **Code only** gives you a production patch for the preview. **Report** contains the run evidence. The source checkout stays unchanged. Verify sandbox cleanup in the activity log.

## Development

```sh
python -m unittest discover -s tests -v
python -m shrinkray --help
```

The Python demo uses the standard library and Git. Some optional tests need the Daytona SDK, pytest, Node.js or Go. Local mode executes project code directly. Use trusted checkouts only.

## License

ShrinkRay is available under the [MIT License](LICENSE). The bundled [DM Sans](examples/posy/static/dm-sans-license.txt) and [DM Serif Display](examples/posy/static/dm-serif-display-license.txt) fonts retain their own licenses.
