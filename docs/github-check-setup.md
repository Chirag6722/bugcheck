# Set up the GitHub check

> **We have tried this on GitHub only in our own project,** with [our small example](../.github/workflows/bugcheck.yml): by hand on 29 December 2026, and for one pull request of our own on 31 December 2026. The logs showed the same results as on a laptop. We have not looked at the summary there yet. We have not tried the weekly run, a pull request from a fork, a run that waits for an approval, or a bigger project.

## What it does

Would your tests notice a broken output? bugcheck finds out. It breaks one output of your Verilog design at a time, in a copy, and runs your own tests. If they still pass, they did not notice it. bugcheck itself never changes your project. But if your tests use the full path of the real project, [they can still write there](details.md#limits).

It needs a test command that already runs on GitHub, with Icarus Verilog or Verilator.

**Careful:** bugcheck runs your tests directly on the computer of the job, without a container of its own, so if you also start it for pull requests, a stranger's code can read everything in that job and use the internet.

## 1. Add one file

Save this as `.github/workflows/bugcheck.yml` on your main branch:

```yaml
name: bugcheck
on:
  workflow_dispatch:         # by hand, with a button
  schedule:
    - cron: "17 3 * * 1"     # once a week, Monday 03:17 UTC
permissions:
  contents: read
jobs:
  information-only-always-green:
    runs-on: ubuntu-24.04
    timeout-minutes: 40
    steps:
      - uses: actions/checkout@FULL_COMMIT
        with:
          persist-credentials: false
      # Here: the setup steps from your own test job, for example to install the simulator
      - uses: Chirag6722/bugcheck@FULL_COMMIT
        with:
          file: rtl/fifo.v
          test: pytest tb/weak
          minutes: 20
```

Then change these places:

| Place | What to write |
|---|---|
| `FULL_COMMIT` | The long commit number of the version that you want. A name such as `v1` can later point to other code |
| `# Here: ...` | The steps that your tests need. Copy them from your own test job |
| `file` | One design file |
| `test` | Your test command, in one line. It starts in the top folder of your project and must end with an error if a test fails. It runs with `sh`, not `bash`. If it is long, put it into a script |
| `minutes` | bugcheck stops after this time, without an answer. If you leave it out, it is 20 |
| `module` | Add this line only if the file has several modules |

For a second design file, add the last step again with another `file`.

## 2. Start it

On GitHub, open **Actions**, then **bugcheck**, then **Run workflow**. After that, it also runs once a week. In a public project, GitHub switches the weekly run off if nothing happens in the project for 60 days.

It takes about 3 runs of your tests, plus 3 for each output that your tests check, and up to 12 for one that they miss.

## 3. Read the result

Open the run. The summary has one line for each output. [Here is an example](github-check-example.md).

| Word | Meaning |
|---|---|
| **not noticed by this command** | bugcheck broke this output, and your command passed every time. Look at this one first |
| **partly noticed by this command** | Your command noticed some breaks, but not all |
| **not noticed on the pin** | Your command passed while this output was wrong on its pin. Only when the design itself used the wrong value too, it failed, or the simulation did not end. Let a test read this pin. The summary also says when you can leave it |
| noticed | Your command failed each time, as it should. Smaller mistakes can still slip through |
| noticed, but only if a test that does not end counts for you | Your command missed nothing, but at least once the tests did not end, and bugcheck stopped them after about three times their normal simulated time |
| can't tell | There is no reliable answer. The reason is next to it |

It is only about this one command. Other tests of your project may notice more.

**Green does not mean that your tests are good.** It only means that bugcheck ran. Always read the summary.

| Colour | Meaning |
|---|---|
| Green | There is a result, good or bad. Or "no answer", with the reason |
| Red, and the summary says "bugcheck could not start" | Something in the file above is wrong, for example a file name. The summary says what. This says nothing about your tests |
| Red, without that | Another step failed, GitHub stopped the job because `timeout-minutes` was too short, or your setup steps chose a Python older than 3.10. The log says which |

## 4. Before you add it

1. **Others can read the result.** In a public project, that is everybody with a GitHub account.
2. **In a public project, never run it on your own computers** ("self-hosted runners"). A stranger's code could stay there.
3. **In a private project, leave write tokens and secrets off for forks.** That is a setting of the project. bugcheck needs neither.
4. **`timeout-minutes` must be longer than everything together:** your setup steps, and `minutes` of every bugcheck step. If GitHub stops the job first, it is not green, and the summary can be missing.
5. **At most 20 bugcheck steps in one job.** GitHub shows only 20 summaries and drops the rest without a word.
