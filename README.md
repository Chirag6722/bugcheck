# bugcheck

![Moving picture. It begins with a drawing on our website: a bug in a serial receiver makes its letters wrong, and the project's own test still says pass. Then the bugcheck command of this page runs on a small timer and prints a table: busy is NOT CHECKED, done is CHECKED, count is PARTLY CHECKED. It ends with the report page of that run: 2 of 3 outputs can be wrong, and the tests still pass.](docs/bugcheck.gif)

**This is an early version, 0.2.** The [website](https://chirag6722.github.io/bugcheck/) shows in pictures what bugcheck does.

bugcheck shows which outputs of a Verilog design your tests do not check.

It copies your project, breaks one output in the copy, and runs your own tests. It does this in three ways: every bit flipped (0 becomes 1, and 1 becomes 0), always 0, and always 1. bugcheck calls the last two "stuck at 0" and "stuck at 1". If the tests still pass every time, they do not check that output. bugcheck itself never changes your project.

## Install

You need Linux, Python 3.10 or newer, git, and Icarus Verilog, the program that simulates the design. On Ubuntu:

```bash
sudo apt update
sudo apt install python3 git iverilog
```

`apt` asks for your password (you see nothing while you type it), and then "Do you want to continue? [Y/n]". Type `y`.

bugcheck itself needs no installation. Get it, and go to its folder `friend`:

```bash
git clone https://github.com/Chirag6722/bugcheck
cd bugcheck/friend
```

If you already have an older version, type `git pull` in the folder `bugcheck`. [What is new](https://github.com/Chirag6722/bugcheck/blob/main/CHANGES.md) says what is different, also in the exit codes.

## Your first report

> **Careful: bugcheck runs the project's own tests directly on your computer.** This code can read your files and use the internet, as if you started the tests yourself. bugcheck has no container of its own. So only use it on projects that you trust, or run it in a container or a virtual machine.

This checks a small timer that comes with bugcheck. It has three outputs, and its test passes. But is it a good test?

```bash
./bugcheck --project example --file timer.v --test "iverilog -g2012 -o sim timer.v test.v && vvp -n sim" --json result.json
./bugcheck-report result.json report.html
```

The test command runs inside a copy of the project folder, here `example`. So it says only `timer.v`. While it runs, you read "They fail, as they should: so they use this file". That is good news: the test noticed a deliberate error, so it really uses this design file.

Open `report.html` in your browser. It is in the folder `friend`. It should say **1 NOT CHECKED, 1 PARTLY CHECKED, 1 CHECKED**: nobody looks at the output `busy`, and `count` is only partly checked. [This page](https://github.com/Chirag6722/bugcheck/blob/main/friend/README.md#step-4-repair-the-test) shows how two new lines repair the test.

In the table that bugcheck prints, `passed` is the bad word: the output was wrong, and the test did not notice it. `failed` means that the test noticed it.

To do it again, choose a new name in place of `result.json`. bugcheck never writes over old results. You can also [add your own words](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md#add-your-own-words-to-the-page) to the page, for example what each signal does.

## Your own project

Remember the warning above: bugcheck runs your test command many times, directly on your computer.

Go to your project folder, and type the path to bugcheck. If you typed `git clone` in your home folder, it is `~/bugcheck/friend/bugcheck`. Use the names of your own files:

```bash
~/bugcheck/friend/bugcheck --project . --file mydesign.v --test "iverilog -g2012 -o sim mydesign.v mytest.v && vvp -n sim" --json ~/result.json
~/bugcheck/friend/bugcheck-report ~/result.json ~/report.html
```

- `--file` is one design file, for example `rtl/mydesign.v`. If it has several modules, add `--module NAME`. If you have several design files, start bugcheck once for each, with the same test command.
- `--test` is the command that you type in this folder to run your tests.
- `--json` is the result file. It must be outside your project folder. After a change, choose a new name, such as `result2.json`.
- **The test command must end with an error when a test fails.** In Verilog, let the test call `$fatal(1, "what is wrong")`. A test that only prints "FAIL" is not enough.
- **Use only paths inside the project.** If your tests use the full path of the real project, such as `/home/me/mychip/build`, [they can still write there](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md#limits), and not in the copy.
- **If your tests need Python packages,** for example cocotb, first activate the Python environment in which they run. It needs Python 3.10 or newer. You can also install bugcheck there, with `pip install -e ~/bugcheck`, or with `uv pip install -e ~/bugcheck` if uv made the environment. Then the commands are only `bugcheck` and `bugcheck-report`.

## The six answers

**`PIN NOT CHECKED` means: your tests did not notice that this pin was wrong.** You can see it if your design reads the output itself, for example a counter or a "valid" signal. The tests passed while only the pin was wrong. Only when the design itself used the wrong value too, a test failed, or the simulation did not end. **What to do:** let your test compare this output itself with the right value, in every step. Then the answer can become `CHECKED`.

**`CAN'T TELL` is not an error, and not a bad mark for your test.** The table gives the reason. What you can do:

- "the tests printed an error but did not fail": let the test call `$fatal`, as above.
- "the time ran out": maybe your design file has no `` `timescale `` line, and is compiled before a test bench that has one. Then copy that line into the design file.

| Answer | Meaning |
|---|---|
| `NOT CHECKED` | Every break that changed something passed. The output was wrong, and the tests did not notice, also in a second run. |
| `PARTLY CHECKED` | Some breaks passed and some were noticed. |
| `PIN NOT CHECKED` | The tests passed while only the pin was wrong. See above. |
| `CHECKED` | Every break that changed something was noticed. |
| `CHECKED?` | No break was missed, but at least one only made the tests run without an end, and bugcheck stopped them. It is CHECKED only if that counts for you. For a clear answer, give your test bench a time limit that ends with an error, after about twice the normal time. |
| `CAN'T TELL` | There is no reliable answer. The reason is next to it. |

If the tests still pass with a deliberate error in the design file, it says `NOT USED BY THIS TEST`.

**Did bugcheck say something wrong or unclear?** Please [tell us with this form](https://github.com/Chirag6722/bugcheck/issues/new?template=wrong-or-unclear.yml). You need an account on GitHub for it, and everybody can read what you write there.

## The most important limits

- **bugcheck checks your tests, not your design.** If the design has a mistake and the test expects the same mistake, everything is `CHECKED`.
- **`CHECKED` does not mean fully checked.** bugcheck breaks the whole output, all the time. A smaller mistake can still slip through.
- **An output that never changes in your tests is not fully tested.** For example, an error signal stays off all the time. Then a chip that never reports an error would still pass. The table says `no change` for this break, and it does not count.
- **Tests must not share things outside the project folder**, such as a network port. Two copies run at the same time. If yours do, add `--jobs 1`.
- It cannot break `inout` pins, arrays, custom types, or outputs inside an `` `ifdef ``. They get `CAN'T TELL`.
- Designs written in Python (Migen, LiteX, Amaranth) do not work with bugcheck yet. Their tests often use no Verilog file at all, or make a new one each time, so a change by bugcheck does not reach them.
- It has been tried only with Icarus Verilog 12 and Verilator 5.020.
- **Only with Verilator:** bugcheck cannot know if a test waits for ever or is only slow. This break then counts as `can't tell`.
- **Only with cocotb before version 2, started with `make`:** it ends without an error even if a test failed. bugcheck then reads cocotb's results file. Give every test its own file, with "results" in its name and ending in `.xml`, inside the project, and do not hide the output. Otherwise bugcheck can say `NOT CHECKED` although a test failed.

[More details](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md): what each run means, checks inside the design, exit codes, and all limits.

## Licence

bugcheck has the [Apache License 2.0](https://github.com/Chirag6722/bugcheck/blob/main/LICENSE). You may use it, change it and pass it on, also in a company. The fonts and the 3D library of the website belong to others and have their own licences, in `website/fonts` and `website/three`.
