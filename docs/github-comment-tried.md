# The comment under a pull request: what we have tried on GitHub, and what not

**Please do not use the comment yet.** bugcheck has a second workflow that can write a comment under a pull request. We have tried it on GitHub on one day only, in our own project, under one pull request of our own. This page says exactly what that try showed, and what it did not show.

The check itself, which is the first workflow, is another thing: see [how to set it up](github-check-setup.md).

## What we tried, on 31 December 2026

One pull request of our own, [number 1 of this project](https://github.com/Chirag6722/bugcheck/pull/1), from a branch in the same repository. It changed only the test of our small example. Before the try we wrote down what must happen in each step. Every step ended as written.

| | What we did | What happened on GitHub |
|---|---|---|
| 1 | Opened the pull request | The first workflow ran by itself and was green. Then the second workflow ran by itself, was green, and wrote exactly one comment: "bugcheck: 1 not noticed, 1 partly noticed, 1 noticed", with a table of the two outputs. It was the text that we had written down before, byte for byte, with the commit and the number of the run put in |
| 2 | Looked at who wrote the comment | `github-actions[bot]`, a bot. The second workflow knows its old comment by this author and by its first line |
| 3 | Pushed a second commit | Both workflows ran again and were green. The same comment was changed and named the new commit. There was no second comment |
| 4 | Ran the first workflow again for the same commit ("Re-run all jobs") | Both workflows were green. Still one comment, with the same text |
| 5 | Pushed a third commit, with a test that notices every break | The same comment then said "bugcheck: 3 noticed", without a table |
| 6 | Started a small workflow by hand, in which the test command prints a line that GitHub would read as a command | GitHub made no mark from that line. This step ran with version 0.2.0 of the check |

## What we have not tried

- **A pull request from a fork,** which is a copy of the project in somebody else's account. The two workflows are made for this case, and it is the one that we have not tried on GitHub. Our tests cover it only with a GitHub that we made up.
- **A run that waits for the approval of the project's owner.**
- **Another project than our own,** and a design that is bigger than our small example with its three outputs.
- **Two runs at the same time.** No run was stopped by a newer push, and no two runs of the second workflow were there together.
- **Most texts of the comment.** Only two stood on GitHub: the table with "not noticed" and "partly noticed", and "3 noticed". These never stood there: "no answer", "this command still passes with a deliberate error in the design file", "First check the test command", the rows "not noticed on the pin" and "can't tell", a table with more than 20 rows, and a result that is too big for a comment.
- **Every case in which the second workflow writes no comment,** for example when the first run saved no result.

## What we know is not right

- **The comment does not compare with the base branch.** So it can name gaps that are older than the pull request. It says so itself: "What is not noticed can be older than this pull request. bugcheck did not compare."
- **One line in a log was not true.** In step 4, the log of the second workflow said "changed our old comment". The text was the same, and nothing changed on GitHub.
- **Which saved result is the newest.** If one run has more than one saved result, this version takes the one with the highest number. On GitHub these numbers do not grow with time: we saw that in this try. A run of the first workflow saves only one result, so we know no case in which this does harm.
