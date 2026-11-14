# How it works

You give the loop a written spec. It builds the change on its own git branch, runs your tests,
has the change reviewed, and opens a pull request for you. Plain code decides every next step.
Claude (or Cursor) is called only for the steps that need judgment, such as writing code or
reading a review. When the loop cannot finish, it stops and asks you.

## The whole loop

```mermaid
flowchart TD
    S["Accepted spec<br/>you queue it"] --> W["Queue: own worktree<br/>and branch per spec"]
    W --> SR["Spec review<br/>spec_reviewer, optional"]
    SR --> I
    W --> I["Implementer<br/>writes the change"]
    I --> G{"Gates<br/>your tests, code runs them"}
    G -- "red" --> GT["Gate triager<br/>fix, retry, waive, escalate"]
    GT -- "fix" --> I
    GT -- "retry" --> G
    G -- "green" --> PK["Packet builder<br/>code, lean only"]
    PK --> MA["Review marshal<br/>maps criteria, lean only"]
    MA --> RV["Reviewers in parallel<br/>conformance, test, adversarial"]
    RV --> CO["Findings collator<br/>lean only"]
    CO --> SC{"Scoring<br/>code"}
    SC -- "fix" --> I
    SC -- "borderline" --> RT["Review triager<br/>may waive minor findings"]
    RT --> SC
    SC -- "pass" --> CL["Close, code<br/>rebase, re-run gates"]
    CL --> M(["Pull request<br/>or merge to main"])
    classDef agent fill:#dbeafe,stroke:#2563eb,color:#000
    classDef code fill:#f1f5f9,stroke:#64748b,color:#000
    classDef lean fill:#fff3bf,stroke:#b58900,color:#000
    class SR,I,GT,RV,RT agent
    class W,G,SC,CL code
    class PK,MA,CO lean
```

Blue boxes are **personas**: a persona is one fresh Claude run for one judgment step. It returns
one verdict, and code acts on it. Grey boxes are plain code. Yellow boxes exist only in
[lean mode](lean.md), an optional setup you do not need on day one. Without lean mode, the
reviewers go straight to scoring. The spec review box applies when the loop is asked to write the
spec from an idea first. Who does each job is on [Who does the work](personas.md).

## One run, in plain words

A **campaign** is one spec's trip through the loop. Each campaign gets its own branch and its
own git worktree (a separate checkout), so your working copy is never touched.

1. **Queue.** You run `nw queue add` for an accepted spec. The loop makes the branch and worktree.
2. **Implement.** The implementer reads the spec and writes the change. The program commits it.
3. **Gates.** A **gate** is a command you listed for the project, such as your tests. All gates
   run, and a gate passes when it exits with code 0. Your tests and lint are the only hard check.
4. **Gate triage.** If a required gate is red, the gate triager decides: fix it, retry, waive
   (accept the failure as unrelated, with a recorded reason), or escalate to you.
5. **Review.** Reviewers read the change against the spec's acceptance criteria. Code adds up their
   findings into a score. Too many serious findings send the change back to step 2.
6. **Retries are bounded.** The loop makes a limited number of fix rounds. The default profile
   allows three.
7. **Close.** The branch is rebased onto the base branch, the gates run again, and the loop opens
   a pull request (or, if you configured it, merges directly).
8. **Parked.** If the loop runs out of retries or hits something it cannot decide, it **parks**
   the campaign: it stops and records why. You then decide what to do.

## What you see, and when you are asked

Everything the loop does is appended to the campaign's **ledger**, a log file of events.
`nw campaign log CAMPAIGN` prints it, and `nw queue watch` shows the loop live.

![nw queue watch](../assets/captures/cli-queue-watch.svg)

You are asked in two cases: the campaign is parked, or a pull request is waiting for your merge.
Under the starter setting (policy `pr`), a finished campaign ends as `HANDED_OFF`, which means a
pull request is open and you are the one who merges it. What each stop means is on
[When it stops](operate.md).

Later, when you run several projects, an optional **conductor** session can watch the queue and
resolve routine stops for you, and an optional **steward** can answer questions about one project.
You do not need either to start.

Detail lives in the reference: [Architecture](architecture.md), [States](states.md) and
[Principles](principles.md).
