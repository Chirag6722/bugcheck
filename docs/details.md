# bugcheck in detail

The [README](../README.md) has the short version.

## What the tests did with each break

Every table shows what happened in each run:

| Run | Meaning |
|---|---|
| `passed` | The output was wrong, and the tests still passed, two times. bugcheck looks inside the simulation to be sure that it was wrong. |
| `pin missed` | The design uses this output itself. The tests passed while only the pin was wrong, three times. With the wrong value inside the design too, a test failed, or the simulation did not end. |
| `failed` | A test failed. |
| `did not end` | After about 2.7 to 3 times its normal simulated time, something was still moving in the simulation, and bugcheck stopped it. Usually the tests waited for something that never came. No test failed, so this is a doubt: see `CHECKED?` below. |
| `no change` | The output has that value all the time anyway, so this break changes nothing. It does not count. |
| `can't tell` | There is no reliable answer. The reason is next to it. |

**`CHECKED?` means: CHECKED, but only if a test that does not end counts for you.** An output gets this result if the tests missed no break, and at least one break `did not end`. It has its own number and is never counted as `CHECKED`. bugcheck cannot know what your tests do later: they could still give up without an error.

**`PIN NOT CHECKED` means: in none of these runs did the tests notice that this pin was wrong.** An output gets this result if at least one break is `pin missed`, and each other break is `pin missed`, `passed` or `no change`. If another break was noticed at the pin, a test does look at it, and the answer is `CAN'T TELL` or `PARTLY CHECKED`. If another break is `can't tell`, the answer is `CAN'T TELL` too.

**A missed break runs once more, alone, after all other runs.** It counts only if the tests miss it again. If the second answer is different, the break is `can't tell`: maybe two copies disturbed each other, or the test is random. A noticed break does not run again.

**A break that is missed only at the pin runs a third time, with another random seed.** The reason: a test can look at a pin only with some random seeds. Each of the three breaks has its own one, far away from yours, and you see it on the screen while bugcheck runs. Only if the tests pass there too, the break is `pin missed`. If not, it is `can't tell`, and the reason names the seed. Maybe the tests look at the pin with this seed, or they fail with it also without the break. To find out, run bugcheck again with this `--seed`. This third run finds many of these tests, but not all. For example, it can miss a test in which a later random number or the last digit of the seed decides. And another seed does not help if a test uses real chance without a seed, for example from the time of day. So if your tests use chance, `PIN NOT CHECKED` can be wrong. What to do then stands under [Limits](#limits).

These extra runs cost time: in the worst case a check takes about three times as long.

**These rules are from 29 December 2026.** `pin missed` and `PIN NOT CHECKED` are new in them. Until then such an output was `CAN'T TELL`. The other rules are from 26 December. Older results keep their numbers. A saved file and its page say which rules they used. On 26 December, the limit went from two to three times the normal time, and `got stuck` became `did not end`. Old files keep the old word and its meaning.

## The exit code

The exit code is 0 if every break is noticed, 1 if the tests miss a break or still pass with a deliberate error in the file, and 2 if there is no reliable answer. It is 2 for `CHECKED?` and `PIN NOT CHECKED` too, because 0 must be true without an "if". It is also 2 if the answers are on the screen but could not be saved with `--json`.

It is 3 if bugcheck itself failed. That says nothing about your tests. `bugcheck-report` gives 3 then too.

It is 4 if you must change something first: a wrong option, no such file, a file that cannot be opened, a file with several modules and no `--module`, or a link that leads your tests out of the copy (see the limits).

bugcheck warns if it sees something in the first lines of a module that can hide an output, and then the exit code is not 0. It names the line. For example: a macro, an include file or an interface in the port list. It does not see everything. These forms get no warning:

- A macro in square brackets, such as ``[`WIDTH-1:0]``. bugcheck takes it as a number and does not look into it.
- A module with two first lines and an `` `ifdef `` between them, if the other first line comes from an include file or a macro.
- Some rare port lists where an `` `ifdef `` cuts one port in two: ``output b, `ifdef A input `else c `endif``.

## A time limit

`--minutes 20` stops everything after 20 minutes. Then there is no answer (exit code 2).

## Your test command

Your test command must end with an error when a test fails, like `pytest` does. Two cases are handled for you:

- A cocotb Makefile hides failures, so bugcheck also reads its `results.xml` file. cocotb before version 2, started with `make`, ends without an error even if a test failed. bugcheck then reads cocotb's results file. Give every test its own file, with "results" in its name and ending in `.xml`, inside the project, and do not hide the output. Otherwise bugcheck can say `NOT CHECKED` although a test failed. For example, if one command starts two simulations and both write `results.xml`, the second one deletes the failure of the first.
- If your tests print an error but do not fail, the answer is `CAN'T TELL`, not `NOT CHECKED`.
- The same is true if they write it only into a file inside the project. bugcheck looks for a new line with a word such as "error" or "failed" that no good run printed or wrote, and names the file. It does not read wave files, code, programs and files over 50 MB. It does not see a file that keeps its size and gets its old time back, and it says nothing about a file that it cannot open.

## Is the file even used?

Before it breaks any output, bugcheck asks a simpler question: do your tests use this design file at all? It puts a deliberate error in the file, in a copy. If your tests still pass, it stops there and says `NOT USED BY THIS TEST`. This also shows that your test command can report a failure. If the real time runs out here, bugcheck goes on. But if later no break is `failed` and at least one is `passed`, there is no answer.

To ask only this question, add `--used-only`. That also works for a file without outputs, like a header. Type this example in the folder `friend`:

```bash
./bugcheck --project example --file timer.v --test "iverilog -g2012 -o sim timer.v test.v && vvp -n sim" --used-only
```

| Answer | Meaning |
|---|---|
| `NOT USED BY THIS TEST` | The tests pass even though no tool can read the file. With the same error in every design file, they fail. Usually they do not use the file. But a command can also hide a failure: with `a; b`, only `b` counts. Then use `a && b`. |
| `USED BY THIS TEST` | The tests fail with the error, and the file's module is in the simulation. This does not mean that they check it. |
| no answer | Something is in the way, and bugcheck says what. For example: the file is only compiled but never simulated, or the test command hides errors. |

**An old build cannot hide the error.** bugcheck does not copy what git ignores, or files with the usual names of old builds. If your tests need one of them, it tries again with everything. It says `NOT USED BY THIS TEST` only if git knows every file in the copy. Otherwise one of them could be an old build, so you get no answer, and bugcheck names the files.

## Checks inside the design

A design can check itself, with assertions or with a part that only watches. These checks count, too:

- **A check that only watches sees the wrong value**, just like the outside world. bugcheck knows three kinds: assertions, blocks that can only print or stop the simulation, and parts that have only inputs.
- **If the design itself reads the output**, a missed break is tried once more, now with the wrong value inside the design too. If the tests fail or do not end only then, this break is `pin missed`: no test notices a bug on the way out of the design.
- **If it is not clear what the design does with the output**, a missed break also gives `CAN'T TELL`.

## Limits

- **`CHECKED` does not mean fully checked.** bugcheck breaks the whole output, all the time. A smaller mistake can still slip through.
- **Two copies run at the same time, so the tests must not share anything outside the project folder.** If they write to the same file in `/tmp`, they disturb each other, and the answers would be wrong. bugcheck looks for new and changed files there during the good runs. If it finds any, it runs everything one at a time. It cannot see other shared things, such as a network port or a file in a folder that was already there. For such tests, use `--jobs 1`.
- **If only the real time runs out, this break counts as `can't tell`.** A run may take 30 seconds plus six times a good run. After that, bugcheck stops it, but it cannot know if the test was stuck or only slow. A test that waits for ever always ends like this in these cases:
  - With Verilator, because bugcheck knows no simulated time there.
  - With Icarus Verilog, if your design file has no `` `timescale `` and is compiled before a test bench that has one. Then the design counts in seconds, and bugcheck cannot measure a short test.
  - With a test bench without `$finish`, that ends when nothing is left to do.
  - If the broken module sees nothing move. For example, an adder has no clock. If the test bench has one and waits for ever, no port of the adder changes any more. bugcheck also does not see a clock that comes in through an interface, a type with its own name, a macro or an `` `ifdef ``. If nothing else moves, this break counts as `can't tell`.
- **Your test command must end with an error, and must not hide it.** If it hides the messages and the exit code of the simulator, bugcheck can miss that it could not write down what it saw. That needs about 1,000 open files or a full disk at the same time, so it is very rare. Then `CHECKED` and `NOT CHECKED` can both be wrong.
- If a test waits for something that never comes, and nothing else is left to do, the simulation ends quietly. Then your test command decides, as without bugcheck. Often it ends without an error, and that is a missed break. bugcheck adds a remark: "the tests ended without an error, but not in their normal way". bugcheck's own time limit would keep such a simulation running for longer, and a test can notice that. So a run that went past three times its normal time and then ended by itself does not count, and bugcheck runs the same break again without its limit. One case stays wrong: your command runs several simulations, and a later one runs for as long as an earlier one did. If the earlier one ends late because of bugcheck, the later one can look stuck, and a missed break looks noticed.
- **If your test bench counts every change of an output that has a start value, for example with `always @(led)`, bugcheck can say `failed` for "flipped" although your tests would not notice it.** Then `CHECKED` can be too good, and a gap in the tests stays hidden. The reason: the flipped copy makes one more change at time 0. A bench that compares the value after a clock edge does not have this problem, and `posedge` and `negedge` do not see this change. The same can happen if your design itself counts every change of this output. Then `PIN NOT CHECKED` can stand where `NOT CHECKED` would be right.
- **For a bus, bugcheck looks at all bits together.** If only some bits never move in your tests, it does not say so.
- **For such a bench, "stuck at 0" and "stuck at 1" can depend on where the mistake is.** If the start value stands in a register behind the output (`reg q_r = 1; assign q = q_r;`), bugcheck breaks the line with `assign`, and that makes one change at time 0. So the answer can be `passed`, although the same bench would notice a mistake in the register `q_r`.
- **If some bits of an output have no value (X or Z) while others have one, a missed "flipped" is `can't tell`.** This can happen before a reset. bugcheck cannot be sure there: in Icarus Verilog, one way to flip makes all bits unknown, and the other comes a tiny step too late. The breaks "stuck at 0" and "stuck at 1" are not touched by this.
- **`no change` can be wrong in two rare cases,** if your tests wait for exactly that moment. Then your tests would notice the break, but the table does not count it:
  - The output has no value (X) at first, and then 1 for ever. Then "stuck at 1" is `no change`.
  - The output is 1 only for a moment without any length (`t = 1; t = 0;` in the same step), and otherwise 0. Then "stuck at 0" is `no change`.
- **If your test bench writes to an output of the module itself,** for example `dut.y = 1;`, there is no answer for this file. In bugcheck's copies an output is a wire, and nobody can write to it from outside.
- An output that shares the word `reg` with an array, such as `output reg q, r [0:1]`, gets `CAN'T TELL`.
- If your test command stops the simulation after some seconds, for example with `timeout 5 vvp ...`, a slow or fast moment of the computer can make a missed break look noticed. Let the test bench stop itself at a simulated time instead.
- A test can give up without an error. If it then prints a word such as "error", "failed" or "timeout", bugcheck says `CAN'T TELL`. If it prints no such word, for example only "got 0, expected 1", this can still look like "passed".
- pytest hides what a passing test prints. So if a test prints "error" and still passes, bugcheck cannot see it, and the answer can be `NOT CHECKED`. With `-rP` in the test command it can see it, but the extra text can also turn an answer into `CAN'T TELL`. This happens if a folder has a word such as "error" in its name, and the tests print it together with a random name. Better: let the test fail with an `assert`.
- A check of an earlier signal does not see the wrong value. For example, if the output is `a + b` and an assertion checks only `a`, bugcheck cannot know that. The same is true for a check that sits deeper, inside the part that makes the output.
- The tests run in a copy of the project. If your own environment variable names the original folder, for example `RTL_DIR`, the tests can read the good design there. Then a break has no effect, and the answer can be `NOT USED BY THIS TEST`. Use paths inside the project. Only `GITHUB_WORKSPACE` and `RUNNER_WORKSPACE` point to the copy.
- **Links in your project.** A link to a place inside the project leads to the same place in the copy. If a link leads outside, to a place where you may write, bugcheck stops before it runs your tests: they would write into your real folder. A link to a place where you may not write, such as an installed library, stays. As root you may write almost everywhere, so there bugcheck refuses nearly every link that leads outside.
- A link with the full path of a file that bugcheck does not copy, for example in `.venv`, leads to nothing in the copy. Then your tests can fail there, and bugcheck says so and gives no answer.
- bugcheck looks at everything behind a link that leads outside. On a slow network drive this can take minutes, and `--minutes` works only after it.
- **You can edit your project during a run, if your tests use only paths inside the project.** bugcheck copies it once at the start, and all runs use this copy. So the answer is about your project as it was at the start. If a file changes while bugcheck makes this copy, it copies again, at most 3 times. Then it stops without an answer. It also waits while git changes the files. If your tests need a file that was left out, bugcheck makes a new copy with everything, and the answer is about that moment.
- **But do not edit it if your tests load files by the full path of the real project,** for example with `PYTHONPATH` or after `pip install -e`. Then they use the files as they are now, and not our copy. If a break was noticed, bugcheck runs the good design once more at the end. If that fails, it gives no answer. But it does not notice if you take a check out, or if you break a file and repair it before the end.
- **Your tests must always give the same result.** If they sometimes fail by chance, bugcheck can take that for a noticed break, or it gives no answer because the last good run failed.
- **bugcheck gives your tests one random seed:** 1, or your `--seed`. They get it in `RANDOM_SEED` and `COCOTB_RANDOM_SEED`, and cocotb uses it by itself. Only the third run of a break that is missed at the pin gets another one. A test that looks at an output only with some seeds can miss every break with this one. Then the answer can be `NOT CHECKED` or `PIN NOT CHECKED`, although the test looks at this output with another seed. If your tests use random values, run bugcheck more than once, each time with another `--seed`, and look at the test before you believe the answer.
- **Real chance without a seed is worse,** for example from the time of day: bugcheck cannot set it, and another `--seed` does not help. If a test looks at an output only in some runs, it can miss a break each time that bugcheck runs it. Then the answer can be `NOT CHECKED` or `PIN NOT CHECKED`, although the test looks at this output in other runs. The more rarely a test looks at a pin, the more often this answer is wrong. Here too: run bugcheck more than once, and look at the test before you believe the answer. If the answers are different, a test probably looks at this output sometimes. If they are the same, that is still no proof.
- If git ignores a design file and your tests do not need it, bugcheck does not read it. If a part in that file reads the output, the answer can be `CAN'T TELL` in place of `NOT CHECKED`.
- bugcheck does not copy what is outside your project. If a library or a program there changes during a run, for example by an update, the answer can be wrong. The last good run notices that only if the tests then fail.
- This copy needs room: with two jobs, about three times the size of your project, and with `--jobs 1` about two times.
- **bugcheck cannot see other ways out of the copy.** If a Makefile, a script or an environment variable has the full path of your real project or of a build folder, your tests write there, also with a broken design. Use paths inside the project. If you are not sure, build again after bugcheck.
- If your tests leave a mount in their copy (`mount`, `sshfs`), bugcheck does not remove its folder, because that could delete the files behind the mount. It then says what to do. This is checked on Linux. bugcheck is not made for other systems. There it sees only a mount from another disk, and not one that a program makes while bugcheck removes the copy.
- **bugcheck sends each output through one more signal.** In Icarus Verilog 12, the good copy still changes in exactly the same step as your design. We measured that with 1,200 small designs. So a test that looks at one output in the moment in which another one changes sees the right broken value. For "flipped" there are two ways to write the mistake, and the second one comes a tiny step later. So `passed` counts only if your tests miss both.
- **An open drain output often gets no clear answer.** Such an output is only 0 or released (`Z`), and a pull-up outside makes the 1. Inside the module bugcheck never sees a 1, so it does not try "stuck at 0". It then says `can't tell` for this break, with the reason. The same is true for an output that is only 1 or released. Verilator does not know `Z`, so there bugcheck cannot see that an output was released. In the one example that we tried with Verilator, bugcheck gave no answer, because the test already failed in its good copy.
- It cannot break `inout` pins, arrays, custom types, or outputs inside an `` `ifdef ``. It lists them as `CAN'T TELL`.
- **Designs written in Python (Migen, LiteX, Amaranth) do not work with bugcheck yet.** Their tests often use no Verilog file at all, or make a new one each time, so a change by bugcheck does not reach them. Then there is no answer. bugcheck says for example "the tests pass even with a deliberate error in every design file", or that the tests write the file themselves.
- It has been tried with Icarus Verilog 12 and Verilator 5.020.

## Save the results and make a page

`--json FILE` also saves the results in a new file. `bugcheck-report` makes a page from it, which works without internet and on a phone.

- If a run has no results, for example because it was stopped, the file only says why. `bugcheck-report` makes no page from such a file.
- The file appears only when it is complete. If bugcheck cannot even begin, for example because of an unknown option, there is no file.
- The file must be outside the project folder. bugcheck never writes over an older file.
- **`bugcheck-report` writes over the page file that you name,** also if it is not a page of bugcheck. If something goes wrong, the older file stays as it was. The folder of the page must allow new files, because the new page is written beside the old one first. If something stops `bugcheck-report` in that moment, for example `kill`, a file with the ending `.part` can be left over. You can delete it.
- **The page shows your test command exactly as you typed it.** So do not write a password or a private path in it if you want to share the page.
- The version in the file says if something in the project was changed since the last commit. It does not see files that git ignores, and files for which you told git not to look (`git update-index --assume-unchanged`). Four rare cases are also not seen:
  - a changed submodule inside another submodule that has the setting `submodule.<name>.ignore=all` for it
  - a submodule inside another submodule, if somebody unpacked its files by hand
  - a design file that is a link to a second link, if git ignores the second one
  - another file that is a link to a changed, read-only file outside the project folder
- One run checks one design file. `bugcheck-report` can put several files on one page, but only if they have the same project, the same project version, the same bugcheck version and the same seed. Both versions must be exact git commits, without changes that are not committed.
- That needs the install from the README (`-e`). Installed in another way, bugcheck does not know its own commit, so each page can show only one file.
- If the answer is `NOT USED BY THIS TEST`, the file says that, and there is no page.
- bugcheck does not know which simulator your tests use, so the page does not name it.

The [report_page.py](../src/bugcheck/report_page.py) file describes the format.

### Add your own words to the page

bugcheck cannot know what a signal is for, or which problem is the most serious one. You can write that in a second file:

```json
{
  "format": "bugcheck texts 1",
  "most serious": {"module": "fifo", "output": "full", "only while": "NOT CHECKED",
                   "text": "Data can get lost, and the tests still pass."},
  "signals": {
    "fifo": {
      "full": {"what it does": "Is 1 when there is no more room.",
               "how to fix it": "Write 16 times without reading.", "only while": "NOT CHECKED"}
    }
  },
  "notes": ["Anything else that a reader must know."]
}
```

Put this file next to your result file. For the example of the README, that is the folder `friend`. There, type:

```bash
./bugcheck-report result.json report.html --texts texts.json
```

- bugcheck never changes this file. So after a new run, give it again, and your words are still there.
- You can leave out `most serious`, `signals`, `notes`, and each text about a signal. If only some signals have a description, the others say so on the page. Only `only while` must be there with `most serious` and with `how to fix it`.
- `only while` is the result that the output had when you wrote the text. With any other result, or if bugcheck now finds no missed break of this output, the text is not on the page, and `bugcheck-report` tells you to read it again. So an old text cannot say something that is no longer true. A text for `PARTLY CHECKED` or `CAN'T TELL` can still get old if the breaks change but the result does not, so read it again after a new run.
- `what it does` and `notes` always stay. Write there only what does not depend on the results. The page shows your notes under their own title.
- The texts need module names that are different. If two files on one page have a module with the same name, make one page for each.
- A signal name that the design does not have gives an error and no page.

## Install it in a Python environment

You do not have to install bugcheck: the file `friend/bugcheck` starts it. But if your tests have their own Python environment, you can install it there. It needs Python 3.10 or newer, and no other packages. Activate the environment, and type:

```bash
pip install -e /path/to/bugcheck
```

If the computer says that it does not know `pip`, the environment was probably made with uv. Then type `uv pip install -e /path/to/bugcheck`. After that, the commands are only `bugcheck` and `bugcheck-report`.

## Test bugcheck itself

Most of these tests start a simulator. You need [uv](https://docs.astral.sh/uv/getting-started/installation/), a tool that makes Python environments. Go to the folder `bugcheck`, and type these lines. The third one also installs the packages that only the tests need. We used these versions only with Python 3.10.

```bash
uv venv --python 3.10
source .venv/bin/activate
uv pip install -e . -r requirements-tests.txt
pytest
```

One of the tests checks the numbers in the README and on the website: each one must come from a saved result in `tests/saved/`, or be on a list with a reason. To start only this check, type `python3 tests/check_numbers.py`.
