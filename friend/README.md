# Try bugcheck, step by step

**This page is for everybody.** You do not need to know anything about chips. Just follow it from the top.

If you see signs such as ` ``` ` or `**` on this page, they only make the text look nice. They are not part of a command.

## What is this about?

- **A chip design** is a text that says what a chip must do. It looks a bit like a computer program. Ours is written in a language called Verilog.
- **An output** is a signal that the chip sends out, for example "I am ready". It is made of zeros and ones.
- **A test** is a second text. A program on your computer plays the chip, and the test looks if the outputs are right. If something is wrong, the test must fail.

**The problem:** a test can forget to look at an output. Then nobody notices a mistake there.

**What bugcheck does:** it makes a copy of the design, breaks one output on purpose, and runs the test again. If the test still passes, nobody checks that output, or not well enough. Your own files are not changed.

# Part 1: try it

## Step 1: install

You need a computer with Linux. We have never tried bugcheck on Windows or on a Mac.

You also need Python 3.10 or newer, and Icarus Verilog, the program that plays the chip. On Ubuntu, open a terminal (a window for typed commands), and type these two lines, one after the other. The computer asks for your password. **You see nothing while you type it, and that is normal.** If it asks "Continue?" or "Do you want to continue?", type `y` and press Enter.

```bash
sudo apt update
sudo apt install python3 iverilog
```

- **The computer prints many lines.** You do not have to read them. If it says that some packages can be upgraded, you do not have to do that.
- **If you read "Waiting for cache lock",** the computer is installing its own updates. Just wait. It goes on by itself.
- **How long does it take?** In our tests it took less than a minute. With a slow internet connection it takes longer.

We tried these two lines on 27 December 2026 with new, empty systems of Ubuntu 24.04 and 26.04, but not on a real new computer. Both installed version 12 of Icarus Verilog.

To see your version of Python, type this. The number must be 3.10 or higher, for example 3.12:

```bash
python3 --version
```

## Step 2: get bugcheck

bugcheck itself needs no installation. git is the program that downloads it. Type these three lines:

```bash
sudo apt install git
git clone https://github.com/Chirag6722/bugcheck
cd bugcheck/friend
```

Now you are in the folder `friend`. All commands below work only there. In a new terminal, go to it again with `cd` first. To see if you are in the right place, type:

```bash
ls
```

You should see these names: `README.md  bugcheck  bugcheck-report  example`

**If you already have an older bugcheck,** do not download it again. Type `git pull` in the folder `bugcheck`. [This page](https://github.com/Chirag6722/bugcheck/blob/main/CHANGES.md) says what is new.

## Step 3: look for gaps in a test

The folder `example` has the design of a small timer, like one for eggs: you press start, it counts ten steps, and then it rings once. It has three outputs:

| Output | What it says |
|---|---|
| `busy` | 1 while the timer is running, and 0 when it is not |
| `done` | The bell: 1 for one step at the end |
| `count` | A number: how many steps it has counted |

There is also a test for the timer, and it passes. But is it a good test? Copy this whole line into the terminal and press Enter:

```bash
./bugcheck --project example --file timer.v --test "iverilog -g2012 -o sim timer.v test.v && vvp -n sim"
```

You do not have to understand the part in quotes. It is the command that runs the test. First bugcheck prints what it is doing. It also tries a mistake on purpose, so it is normal that you read "They fail" there. After a few seconds you see this table, and a few lines below it:

```text
  output  result          flipped  stuck at 0  stuck at 1
  busy    NOT CHECKED     passed   passed      passed
  done    CHECKED         failed   failed      failed
  count   PARTLY CHECKED  passed   failed      passed
```

Each output was broken in three ways: "flipped" (each 0 becomes a 1, and each 1 becomes a 0), "stuck at 0" (always 0) and "stuck at 1" (every 0 and 1 in it is always 1).

**"failed" is good here, and "passed" is bad.** "failed" means that the test noticed the broken output. "passed" means that the output was wrong, and the test did not notice it.

- **`done` is fine.** The test noticed all three breaks.
- **Nobody looks at `busy`.** It can be wrong all the time.
- **`count` is only partly checked.** The test only wants that it is not 0 at the end. So 5 is as good as 10.

**If you do not see the table:**

| The screen says | What to do |
|---|---|
| `No such file or directory` | You are not in the right folder. Go back to step 2. |
| `iverilog: not found` | The install did not work. Go back to step 1. |
| `Permission denied` | Write `python3 ./bugcheck` in place of `./bugcheck`. |
| Nothing new for some minutes | To stop bugcheck, hold the key Ctrl and press C. |

## Step 4: repair the test

Open the file `test.v` in the folder `example`: click on it with the right mouse button, choose "Open with", and then a text editor. Change two places, and copy the lines exactly. Only the spaces at the start of a line do not matter.

1. Find the line `if (done) pulses = pulses + 1;`. Add these two new lines below it. The test then looks in every step, and not only at the end:

   ```verilog
   if (busy !== (i < 9)) $fatal(1, "busy is wrong");
   if (count !== (i < 9 ? i + 1 : 10)) $fatal(1, "count is wrong");
   ```

   The first line says: `busy` must be 1 while the timer runs, and 0 after that. The second line says: `count` must go up by one in every step until it is 10, and then stay 10. If not, the test fails. (They say 9 and not 10, because the timer has already made its first step when the test looks for the first time.)

2. Find the line that begins with `if (count == 0)`, and delete it. It looked at `count` only once, at the end. Your new line does more.

Save the file, and run the command of step 3 again. Now all three outputs should be `CHECKED`: the test notices every break.

If you read "syntax error", one sign in your new lines is wrong. The number in front of it says where to look: `test.v:22` means line 22 of the file `test.v`.

If it still does not work, do not worry. The file `better_test.v` in the same folder is the repaired test. You can compare it with yours, and step 5 uses it.

## Step 5: make a page with the results

These two commands save the results and make a page from them. Type them one after the other:

```bash
./bugcheck --project example --file timer.v --test "iverilog -g2012 -o sim timer.v better_test.v && vvp -n sim" --json result.json
./bugcheck-report result.json report.html
```

If the computer says "Permission denied", write `python3 ./bugcheck` and `python3 ./bugcheck-report` at the start of the lines.

Now there is a new file `report.html` in this folder. Open it with a double click, and your browser shows it. It works without internet.

If you want to do this step again, choose a new name in place of `result.json` in both lines. bugcheck never writes over old results.

You are done. Part 2 is only for people who have a chip design of their own.

# Part 2, optional: use it on your own design

This part needs some knowledge of Verilog and tests.

## Start it

> **Careful: bugcheck runs your test command directly on your computer, many times.** The tests run with your own rights. They can read your files and use the internet, as if you started them yourself. bugcheck has no container of its own. If you downloaded a project and do not trust it, run bugcheck in a container or a virtual machine.

Go to your project folder, and type the path to bugcheck. If you typed `git clone` in your home folder, it is `~/bugcheck/friend/bugcheck`. Use the names of your own files:

```bash
~/bugcheck/friend/bugcheck --project . --file mydesign.v --test "iverilog -g2012 -o sim mydesign.v mytest.v && vvp -n sim" --json ~/result.json
~/bugcheck/friend/bugcheck-report ~/result.json ~/report.html
```

- `--file` is one design file. If your files are in folders, start in the folder above them, and type for example `--file rtl/mydesign.v`. If you have several design files, start bugcheck once for each, with the same test command.
- `--test` is the command that you type in this folder to run your tests. **It must end with an error when a test fails.** In Verilog, let the test call `$fatal(1, "what is wrong")`. A test that only prints "FAIL" is not enough. Join steps with `&&`, not with `;`.
- `--json` is the result file. It must be outside your project folder. After a change, choose a new name, such as `result2.json`, in both lines. bugcheck never writes over old results.
- If the file has several modules, add `--module NAME`.
- If your tests need a Python environment, for example for cocotb, activate it first.

**How long does it take?** bugcheck runs your tests about three times for each output, two at a time. If one test run takes 30 seconds, 20 outputs need about 15 minutes, and more if the tests miss a lot. If your design uses the module thousands of times, it takes much longer.

## The page with the results

- **The first sentence of the page can count too few outputs.** It counts outputs with `NOT CHECKED` and `PARTLY CHECKED`. But an output with `CAN'T TELL` can be wrong too. The numbers directly below the sentence are complete, so look at them.
- **`bugcheck-report` writes over the page file that you name,** here `report.html`, also if it is another file of yours.
- **The page shows your test command exactly as you typed it.** So never write a password in it.
- [This page](https://github.com/Chirag6722/bugcheck/blob/main/docs/details.md#add-your-own-words-to-the-page) shows how to add your own texts to the page (`--texts`).

## The six answers

| Answer | Meaning |
|---|---|
| `CHECKED` | The tests noticed every break that changed something. |
| `CHECKED?` | The tests missed nothing, but at least one break only made them run without an end, and bugcheck stopped them. You decide if that counts as noticed. |
| `PARTLY CHECKED` | The tests noticed some breaks and missed some. |
| `NOT CHECKED` | The tests missed every break that changed something. |
| `PIN NOT CHECKED` | The tests passed while only the pin was wrong. With the wrong value inside the design too, a test failed, or the simulation did not end. |
| `CAN'T TELL` | There is no reliable answer. The reason is next to it. |

Each break has a word too: `failed` (a test failed, good), `passed` (nobody noticed, also in a second run), `pin missed` (nobody noticed while only the pin was wrong), `did not end` (bugcheck stopped the simulation after about 2.7 to 3 times its normal simulated time, and no test had failed), `no change` (the output has this value all the time anyway) and `can't tell`.

**`PIN NOT CHECKED`: what to do.** Let your test compare this output itself with the right value, in every step. Then the answer can become `CHECKED`. You get this answer if the design also uses the output inside, for example a counter that is an output. If no break of this output has `passed`, and the design checks this signal itself or nobody uses this pin, you can leave it.

**Two answers need your own look:**

- **`CHECKED?`** For at least one break, no test said "this is wrong". The simulation only ran on and on, and bugcheck stopped it. Without bugcheck it might wait for ever, or give up later without an error. If you want a clear answer, give your test bench a time limit that ends with an error. It must come before bugcheck stops the simulation, so before about 2.7 times the normal simulated time. Twice the normal time, counted from the start of the simulation, is a good choice.
- **`can't tell` for "flipped", with a remark about bits without a value (`X`).** Your tests missed this break, but bugcheck is not sure enough to say so. Look at the other two breaks. If they are `passed`, your tests miss real mistakes on this output, although its answer is `CAN'T TELL` and not `NOT CHECKED`.

If your tests still pass with a deliberate error in the design file, bugcheck says `NOT USED BY THIS TEST`. Then look at your build first.

The exit code is 0 if every output is `CHECKED`, 1 if the tests missed something or do not use the file, and 2 if there is no clear answer. 3 means that bugcheck itself failed, and 4 that you must change something first, for example a file name.

## What bugcheck cannot do

- **It cannot tell you if your design is right.** bugcheck checks your tests, not your design. If the design has a mistake and the test expects the same mistake, everything is `CHECKED`.
- **`CHECKED` does not mean fully checked.** bugcheck breaks the whole output, all the time. A smaller mistake can still slip through.
- **Tests must not share things outside the project folder,** such as a file in `/tmp` or a network port. Two copies run at the same time. If yours do, add `--jobs 1`.
- **Use only paths inside the project.** With the full path of your real project, your tests would read or write there and not in the copy. If a link in your project leads outside, to a place where you may write, bugcheck stops before it runs your tests.
- **Your tests must always give the same result.** If they sometimes fail by chance, the answers can be wrong.
- **If your test bench counts every change of an output that has a start value,** for example with `always @(led)`, bugcheck can say `failed` for "flipped" although your tests would not notice it. Then `CHECKED` can be too good. A bench that compares the value after a clock edge does not have this problem.
- **If some bits of an output have no value (`X`) while others have one,** a missed "flipped" gets `can't tell`. This can happen before a reset.
- **`no change` can be wrong in two rare cases,** if your tests wait for exactly that moment: an output that has no value (`X`) at first and then 1 for ever ("stuck at 1"), and an output that is 1 only for a moment without any length ("stuck at 0"). Your tests would notice the break, but the table does not count it.
- **Designs written in Python (Migen, LiteX, Amaranth) do not work with bugcheck yet.** Their tests often use no Verilog file at all, or make a new one each time, so a change by bugcheck does not reach them.
- **If your test bench writes to an output of the module itself,** such as `dut.y = 1;`, there is no answer for this file.
- It cannot break `inout` pins, arrays, custom types, and outputs inside an `` `ifdef ``. They get `CAN'T TELL`. An output that is sometimes released (`Z`) often gets no clear answer.
- If a test gives up without an error and in unusual words, such as "got 0, expected 1", bugcheck takes that as passed. It knows words such as "error", "failed" and "timeout", on the screen and in files inside the project. If it finds one, the break gets `can't tell` and not `failed`, because your test command itself ended without an error.
- cocotb before version 2, started with `make`, ends without an error even if a test failed. bugcheck then reads cocotb's results file. Its name must have "results" in it and end in `.xml`.
- With Verilator, bugcheck cannot know if a test waits for ever or is only slow. This break then counts as `can't tell`. With Icarus Verilog this happens if the design file has no `` `timescale `` and the test bench has one.
- We tried it only on Linux, with Icarus Verilog 12 and Verilator 5.020.

## If bugcheck says something wrong

Did bugcheck say something wrong or unclear about your tests? Then keep the command and everything that it printed. You can write to us under "Issues" on [GitHub](https://github.com/Chirag6722/bugcheck). Everybody can read it there, so never put a private design in it. Look at the page with the results first too: it shows your test command and the names of your project, files and outputs.
