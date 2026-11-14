# nightwright

**nightwright is a command-line tool (`nw`) that turns a written spec into reviewed code on a
branch of your repository, with you approving the result.** You write down what "done" means.
It then runs Claude (or Cursor) in a loop: implement, run your tests, have the change reviewed,
and open a pull request. You merge it.

## The problem

Asking Claude Code to build a feature in one long chat works until it does not. Nothing makes the
agent run your tests every time, nothing records why it did what it did, a bad run can burn money
unnoticed, and a human has to sit there and keep nudging. nightwright puts a small, plain program
around the agent: the program decides what happens next, the agent only does the judgment steps,
and everything is logged.

It is for developers who already use Claude Code (or Cursor) on a git repository with an
automated test command, and want features built without babysitting each one.

## The 60-second picture

```mermaid
flowchart LR
    A["Spec<br/>you write it"] --> B["Loop<br/>implement, test, review"]
    B --> C["Pull request<br/>you merge it"]
    B -. "stuck: asks you" .-> Y(["You"])
```

## What you get

- **Your own tests are the gate.** The loop runs the test and lint commands you list for the
  project. A change that fails them does not move on.
- **Every step is in a ledger you can read.** One log per spec built
  (`nw campaign log`), so you can always see why it did something.
- **Bounded retries and a cost cap.** The loop tries a limited number of fix rounds, and each spec's
  trip through the loop has a dollar cap (see [Profiles and gates](loop/profiles-and-gates.md)).
  When it cannot finish, it stops and asks you.
- **Ideas you own.** Ideas are plain-text org files with stable ids, not a hosted service.
- **A check against the spec afterwards.** `nw spec verify` checks that the finished work meets
  the spec's acceptance criteria.
- **Claude by default, Cursor as an option.**

## Start here

**[Get started](guides/get-started.md)** takes you from install to your first pull request.
Then read [How it works](loop/index.md) for the whole loop in one picture, and
[Write a spec](ideas/index.md) for the part that decides how good the result is.

All the detail (every setting, state and stop reason, and every command) is in the
**Reference** section of the navigation. You do not need it to start.

## And your time

nightwright also records passive time: hours per topic and project come from your Claude Code
and Cursor transcripts and meetings, with no timer. `nw idea clock-in` and `clock-out` add
supplemental wall-time when you want it. See [Daily ops](guides/daily-ops.md) and
[Weekly ops](guides/weekly-ops.md), or [Track time](guides/track-time.md).

=== "The loop at work"

    ![nw queue watch](assets/captures/cli-queue-watch.svg)

=== "Your ideas"

    ![Open ideas](assets/captures/cli-ideas.svg)

=== "The desk (TUI)"

    ![Ideas desk](assets/captures/tui-desk.svg?v=4)

=== "Your time"

    ![Bare nw: today + this week](assets/captures/cli-nw-dashboard.svg)
