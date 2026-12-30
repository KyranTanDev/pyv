# pyv

pyv is an explicit-state model checker for Python. It imports a Python file, runs its functions in
every order from every reachable state, and reports the shortest sequence of calls that breaks a
stated rule.

| | |
| --- | --- |
| **Package** | `pyv-model` |
| **Command and import** | `pyv` |
| **Python** | 3.13, 3.14, 3.15 |
| **Dependencies** | None |

## Terms

| Term | Meaning |
| --- | --- |
| **Model** | The Python file being checked |
| **State** | The values of the model's variables at one moment |
| **Action** | A function that can be called at any moment. One call is one step |
| **Rule** | A condition the model must meet, such as an `@invariant` |
| **Assumption** | Something that limits the search or is taken on trust. Every one is under `assume` |
| **Violation** | A sequence of steps that breaks a rule |

## Contents

**Guide**

- [Getting started](getting-started.md): installation, a minimal model, reading the output
- [Models](writing-models.md): state, actions, parameters, rules and exceptions
- [Decorators](decorators.md): every mark, with its signature and an example
- [Concurrency](async-and-threads.md): `async` actions and threads
- [Stand-ins](outside-services.md): databases, APIs, and data kept inside libraries
- [Modelling existing code](checking-real-code.md): checking a library or an application
- [Finding bugs in libraries](finding-bugs.md): methods that found bugs, and how each search was kept small

**Reference**

- [Command line](command-line.md): options and exit statuses
- [Python API](python-api.md): `check`, results and errors
- [Troubleshooting](troubleshooting.md): messages and unexpected results

**About**

- [Limitations](limitations.md): what a pass covers
- [How it works](how-it-works.md): the search, and equivalents in TLA+

[`llms.txt`](llms.txt) lists a more detailed reference, written for AI agents.
