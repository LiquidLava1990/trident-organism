# Trident Organism

A small program that keeps improving itself, forever, on your own computer,
with a model you run yourself.

It wakes, looks at what it is and what it measured last time, changes its own
code, proves the change with checks it cannot edit, keeps what passed, throws
away what failed, and sleeps. Then it wakes again. You watch and steer it from
a dashboard in your browser. No cloud account, no API key, and no Python
packages to install: the whole thing is the standard library.

`DESIGN.md` is the full spec.

> This is an experiment. It writes and runs its own code all day inside a
> sandbox on your machine. Read "What it can and cannot touch" before you
> start it, and do not run it on a computer you cannot afford to lose time on.

## What you need

- Windows 10 or 11 (the sandbox is a Windows AppContainer).
- Python 3.14 on PATH. Nothing to `pip install`.
- Git on PATH.
- A local model server that speaks the OpenAI chat API and supports tool
  calls: Ollama, LM Studio, llama.cpp server, vLLM, or anything compatible.
- Optional: Node.js, only if you lend it a browser (see "Optional tools").

A model that is good at tool calling and has a large context window makes all
the difference. Small models will wake, but they get little done.

## Start it in five steps

1. Start your model server and load a model. With Ollama, for example:

       ollama pull <a model that supports tools>
       ollama serve

2. Get the code:

       git clone https://github.com/LiquidLava1990/trident-organism.git
       cd trident-organism

3. See what this machine offers. This changes nothing:

       python core\runner.py doctor

4. Set it up, once per folder. This makes the organism's body, its sandbox
   and a Desktop shortcut:

       python core\runner.py setup

5. Start it. Use the Desktop shortcut, or:

       powershell -ExecutionPolicy Bypass -File start.ps1

   The dashboard opens in your browser.

## Pick your model

Open **Settings** on the dashboard and find the **Model** card.

1. Click the button for your server (Ollama, LM Studio, llama.cpp, vLLM), or
   type its address. It always ends in `/v1`, like
   `http://127.0.0.1:11434/v1`.
2. Press **Find Models**. The card lists the models that server has. Pick one.
3. Press **Save Model**. The next wake uses it.
4. Set **context window (tokens)**, just below, to the window your server
   really gives that model. This matters: many servers do not report it, and
   some (Ollama among them) quietly cut a prompt that is too long instead of
   refusing it. With Ollama, raise the model's `num_ctx` first, as high as
   your memory allows, and enter the same number here. The organism then
   summarizes its history before it runs out of room.

**Find Servers** on the same card probes this computer and the local network
it is connected to (containers with published ports included) for model
servers and lists each one it finds; click one to fill its address in and list
its models. It looks only when you press it, so press it only on a network you
may look around on.

If your model does not accept a reasoning setting, set **reasoning effort**
to "off" on the same page.

If the server does not answer, the Home page says so and the organism waits;
nothing breaks. Start the server and it carries on.

The model server is the only thing the organism's core talks to on your
behalf. Only you can change this address: the organism cannot.

## Living with it

- **The dashboard** is at `http://127.0.0.1:18790/` and answers only the
  browser you opened it in. Another program or another person on the network
  gets nothing. To open it again later, use the Desktop shortcut or
  `python core\runner.py open`.
- **Your creature** is the first card on the dashboard's Home page: a small
  pixel creature that is yours alone. Setup picks its kind (one of five) and
  its name once, at random, and keeps them for life in `state\creature.json`;
  the organism cannot change them. It grows slowly with the organism, from an
  egg through fifteen life phases in 80 steps (the last at wake 50,000), and
  its body changes shape seven times on the way. At the adult phase it takes
  a lineage from how the organism has lived so far (Scholar, Wanderer,
  Guardian, Trickster, Weaver, Alchemist or Sentinel), which shapes its look
  for good. It shows what the organism is doing with a little animation for
  each: writing code, reading, running Python, searching the web, taking an
  exam, working with lanes, talking to you, pruning, repairing, exploring,
  playing, sleeping and dreaming, and more; it evolves with a flash when it
  reaches a new form. Delete `state\creature.json` and a new one hatches. To
  see every form and animation without the organism, run
  `python tools\creature_preview.py` and open the page it names.
- **Its goal** is in `body\OBJECTIVE.md`. The default is ambitious. Rewrite it
  to say what you want.
- **Talk to it** in the Chat box. Give it files by dropping them in
  `body\inbox\`. What it makes for you lands in `body\outbox\`, and the
  dashboard shows it.
- **Journal** shows every wake: what it tried, what was kept, what failed.
- **Pause and resume** with the buttons on the dashboard. A pause takes hold
  after the wake that is running.
- **Stop it** with `stop.ps1`. It finishes cleanly; nothing is killed.
- **Start over** by stopping it, deleting `body`, `state`, `sandbox` and
  `logs`, and running setup again. Deleting `state` deletes
  `state\genome_local.md` too, so keep a copy of your notes first.

## Notes about your computer

`state\genome_local.md` is a plain text file you write yourself. What it holds
is added to the organism's laws under the heading THIS COMPUTER. Use it for
what is true of this one machine: its name, a mailbox the organism may use,
anything else it should know about where it lives. The organism reads it but
cannot change it. Save it as UTF-8 text; a file that is not is left out and
the log says so.

Useful commands:

    python core\runner.py doctor     what this machine offers (changes nothing)
    python core\runner.py setup      once per folder
    python core\runner.py run        run in this window, without the shortcut
    python core\runner.py status     its state, as JSON
    python core\runner.py open       open the dashboard as its owner

## What it can and cannot touch

The organism's own code runs inside a Windows AppContainer.

- It can write only inside its `body` folder, and inside folders you grant it
  yourself in `state\granted_roots.json`.
- It cannot read your user profile, your `.ssh` folder or your saved keys and
  tokens.
- Folders listed in `state\fence.json` are off limits even to read. Setup
  writes that file once; edit it by hand to fence more. The organism can never
  change it.
- It can use the internet. Its rules tell it to leave your home network and
  every device on it alone.
- The files that judge its work (`core\`, and its exams) are outside its
  reach. To change its own core it must hand in a proposal, and the whole test
  suite has to pass before the proposal is kept.

Its permissions are on the dashboard under Settings. The strictest mode,
"sealed", takes the network away entirely.

## Optional tools

Out of the box the organism can read and write its own files, run Python in
its sandbox, split work across parallel lanes and talk to you. It can be lent
more, and each is offered only when it is found on your machine and switched
on in Settings:

- Web search and page reading, through a local search service.
- A browser, which needs Node.js.

`python core\runner.py doctor` lists what it found. Without any of them the
organism still runs.

## Tests

    python -m unittest discover -s tests

The suite is large and starts real sandboxes, so it takes a while. To run
only the fast core tests:

    python -m unittest discover -s tests -p "test_org_*.py"

## Layout

- `core/` the fixed part: the runner, the wake loop, the model client, the
  sandbox, the judge and the dashboard.
- `body/` the organism itself. It has its own git history, so every change it
  kept can be read back.
- `state/` what the core keeps: settings, permissions, history, chat.
- `deploy/` scripts for running it on a second machine over ssh. You do not
  need them to run it on one computer.
- `tests/` the test suite.

## License

MIT. See `LICENSE`.
