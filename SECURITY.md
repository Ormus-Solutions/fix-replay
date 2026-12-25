# Security

## What the program does on your machine

- It runs the test files of the repo you point it at, as your user, with your environment. A test can do anything you can do. Use it on a repo whose code you trust.
- It reads the repo and writes only to a clone under `/var/tmp/fix-replay-*`, which it removes at the end. It resolves the path of every test file of a commit before it writes the first one, and writes nothing for that commit when a link in the repo leads outside the clone. This covers the program's own writes, not what the tests do when they run.
- It opens no network connection itself. When the Python that runs it has no pytest, it starts `uvx --with pytest`, and `uv` may download pytest.
- It reads no credentials and sends nothing.

## Reporting a problem

Do not put the details of a vulnerability in a public issue. Use "Report a vulnerability" on the Security tab of this repo. If that button is not there, open an issue that says only that you have a security report, and the maintainer will give you a private way to send it.

Only the newest commit of `main` is supported. There are no releases yet.
