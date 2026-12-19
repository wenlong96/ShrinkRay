# ShrinkRay

Features, fixes, and quick workarounds leave behind duplicate logic, redundant branches, and extra code paths. Over time, that bloat makes the next change harder to review and easier to get wrong. ShrinkRay finds opportunities to simplify production code and gives maintainers test evidence to decide which changes belong in their repository.

ShrinkRay uses AI to propose reductions, unit tests to check behavior, and temporary sandboxes to execute generated code. It deliberately introduces a bug to check whether the new tests can catch it, freezes the tests, and then verifies the refactor. A separate integration sandbox checks that accepted changes still pass together. The result is a Git patch you can review in your normal pull request workflow.
Built for Daytona HackSprint Singapore with **Qwen Cloud**, **Nosana** and **Daytona**.

![ShrinkRay's local demo showing three workers, test results and the activity log](docs/monitor.png)

## Methodology

1. **Pin the input and plan the work.** For a Git repository, the coordinator reads the tracked files at a selected commit. It filters out known test, generated, and vendor paths from the candidate list. In cloud mode, Qwen Cloud ranks eligible file excerpts by simplification opportunity and can suggest how many workers to run. The coordinator enforces concurrency and sandbox limits.
2. **Establish a baseline and isolate each task.** The coordinator runs the existing suite against the original snapshot in a dedicated integration sandbox. A failing baseline stops the run before any task is dispatched. Each cloud task gets its own temporary Daytona sandbox with outbound networking blocked. The host keeps provider credentials and relays inference requests to Nosana. Test stages use fresh checkouts inside the sandbox.
3. **Validate the unit tests with mutation testing.** The worker writes unit tests and proposes a small mutation that deliberately changes behavior. At least two new tests must pass against the original code, and a named new assertion must fail against the mutation. Weak tests get one repair attempt. Once the check succeeds, ShrinkRay freezes and hashes the test file before asking for a refactor. The dashboard’s **Mutation** tab shows which tests caught the bug.
4. **Verify the reduction.** The worker proposes an exact source replacement or a complete revised file. ShrinkRay rejects ambiguous edits and checks that the edit reduces production lines and characters without increasing the estimated branch count. It reruns the original suite and the frozen tests against the edited code and allows one revision using test feedback.
5. **Integrate and export.** The coordinator considers verified edits one at a time in a fresh checkout in the integration sandbox. A candidate must pass with the original suite and tests from previously accepted changes. ShrinkRay exports a review patch, a production-only patch, and a report with diffs, test results, and mutation evidence. These checks cover the behavior exercised by the tests, so maintainers still review the patch before merging.

## Sponsors and their roles

| Sponsor | Role in ShrinkRay |
| --- | --- |
| Qwen Cloud | Plans the run by ranking candidate files, writing task objectives, and recommending worker concurrency in auto mode. |
| Nosana | Serves the worker models that generate unit tests and mutations, propose refactors, and revise proposals using test feedback. |
| Daytona | Provides temporary sandboxes for worker execution and a dedicated integration sandbox for the baseline and combined suite. |
| Alook | Connects a local review bot to the team’s room so reviewers can inspect the run summary and record feedback on a specific patch. |

See what each service receives and how to configure the connections. [Sponsor data flow](SPONSORS.md) · [Integration guide](INTEGRATION.md)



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
