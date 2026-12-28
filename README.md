# bugcheck

**This is an early version, 0.1.** The [website](https://chirag6722.github.io/bugcheck/) shows in pictures what bugcheck does.

bugcheck shows which outputs of a Verilog design your tests do not check.

It copies your project, breaks one output in the copy, and runs your own tests. It does this in three ways: every bit flipped, stuck at 0, and stuck at 1. If the tests still pass every time, they do not check that output. bugcheck itself never changes your project. But if your tests use the full path of the real project, [they can still write there](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md#limits).

## Install

You need Linux, git, Icarus Verilog and [uv](https://docs.astral.sh/uv/getting-started/installation/), a tool that installs Python packages. On Ubuntu:

```bash
sudo apt update
sudo apt install git iverilog curl
curl -LsSf https://astral.sh/uv/install.sh | sh
```

`apt` asks for your password (you see nothing while you type it), and then "Do you want to continue? [Y/n]". Type `y`.

Then open a new terminal, and get bugcheck:

```bash
git clone https://github.com/Chirag6722/bugcheck
cd bugcheck
uv venv --python 3.10 && uv pip install -e .
source .venv/bin/activate
```

In every new terminal, go to this folder and type the last line again.

## Your first report

> **Careful: bugcheck runs the project's own tests directly on your computer.** This code can read your files and use the internet, as if you started the tests yourself. bugcheck has no container of its own. So only use it on projects that you trust, or run it in a container or a virtual machine.

This checks a small timer that comes with bugcheck. It has three outputs, and its test passes. But is it a good test?

```bash
bugcheck --project friend/example --file timer.v --test "iverilog -g2012 -o sim timer.v test.v && vvp -n sim" --json result.json
bugcheck-report result.json report.html
```

While it runs, you read "They fail, so they use it". That is good news: the test noticed a deliberate error, so it really uses this design file.

Open `report.html` in your browser. It is in the folder `bugcheck`. It should say **1 NOT CHECKED, 1 PARTLY CHECKED, 1 CHECKED**: nobody looks at the output `busy`, and `count` is only half checked. [This page](https://github.com/Chirag6722/bugcheck/blob/main/friend/README.md#step-4-repair-the-test) shows how two lines repair the test.

To do it again, first delete `result.json`. bugcheck never writes over old results.

The page can also show your own words, for example what each signal does, and which problem is the most serious one. [Here is how](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md#add-your-own-words-to-the-page).

## Your own project

**bugcheck runs the command that you give with `--test` directly on your computer**, many times. It can read your files and use the internet. If you do not trust the project, run bugcheck in a container or a virtual machine.

If your tests need no Python packages, the installation from above is enough. If they do, for example cocotb, activate the Python environment of your tests and install bugcheck there too: `uv pip install -e /path/to/bugcheck`, or `pip install -e /path/to/bugcheck` if that environment has pip. You need Python 3.10 or newer.

Then give it your project folder (`--project`), one design file (`--file`), and your own test command (`--test`). The command must end with an error when a test fails.

## The five answers

**`CAN'T TELL` is not an error, and not a bad mark for your test.** You will often see it if your design reads the output itself, for example a counter or a "valid" signal. With only the wire outside wrong, the tests passed. With the wrong value inside the design too, they failed or did not end. So bugcheck does not know if your tests look at this output, or only at what the design does with it. The reason is then: "noticed only when the design itself also saw the wrong value".

**What to do:** let your test compare this output itself with the right value, in every step. Then run bugcheck again, and the answer can become `CHECKED`.

| Answer | Meaning |
|---|---|
| `NOT CHECKED` | Every break that changed something passed. The output was wrong, and the tests did not notice, also in a second run. |
| `PARTLY CHECKED` | Some breaks passed and some were noticed. |
| `CHECKED` | Every break that changed something was noticed. |
| `CHECKED?` | No break was missed, but at least one only made the tests run without an end, and bugcheck stopped them. It is CHECKED only if that counts for you. |
| `CAN'T TELL` | There is no reliable answer. The reason is next to it. |

If the tests still pass with a deliberate error in the design file, it says `NOT USED BY THIS TEST`.

## The most important limits

- **`CHECKED` does not mean fully checked.** bugcheck breaks the whole output, all the time. A smaller mistake can still slip through.
- **An output that never changes in your tests is not fully tested.** For example, an error signal stays off all the time. Then a chip that never reports an error would still pass. The table says `no change` for this break, and it does not count.
- **Tests must not share things outside the project folder**, such as a network port. Two copies run at the same time. If yours do, add `--jobs 1`.
- It cannot break `inout` pins, arrays, custom types, or outputs inside an `` `ifdef ``. They get `CAN'T TELL`.
- cocotb before version 2, started with `make`, ends without an error even if a test failed. bugcheck then reads cocotb's results file. Give every test its own file, with "results" in its name and ending in `.xml`, inside the project, and do not hide the output. Otherwise bugcheck can say `NOT CHECKED` although a test failed.
- **With Verilator, a test that waits for ever always gets `CAN'T TELL`,** because bugcheck cannot know there if the test is stuck or only slow. The same is true with Icarus Verilog, if your design file has no `` `timescale `` and is compiled before a test bench that has one.
- It has been tried only with Icarus Verilog 12 and Verilator 5.020.

[More details](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md): what each run means, checks inside the design, exit codes, and all limits.

## Licence

bugcheck has the [Apache License 2.0](https://github.com/Chirag6722/bugcheck/blob/main/LICENSE). You may use it, change it and pass it on, also in a company. The fonts and the 3D library of the website belong to others and have their own licences, in `website/fonts` and `website/three`.
