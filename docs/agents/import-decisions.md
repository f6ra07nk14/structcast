# Import decisions

## 2026-02-26 — Defer module imports until first use

Source record [592d4f71](https://github.com/f6ra07nk14/structcast/commit/592d4f71).
The module docstring, `LazySelectedImporter.__init__` and `LazyModuleImporter` in
`src/structcast/utils/lazy_import.py` recorded the upstream sources and motivation. The following text preserves
that attribution and its original project context.

> Utilities to import modules and classes.
>
> The implementation is based on the following:
> - [lazy-imports](https://github.com/telekom/lazy-imports/tree/main).
> - [optuna](https://github.com/optuna/optuna/tree/master)
>
> Very heavily inspired by optuna.integration._IntegrationModule
> https://github.com/optuna/optuna/blob/master/optuna/integration/__init__.py
>
> Module wrapper for lazy import.
>
> This class wraps the specified modules and lazily imports them only when accessed.
> Otherwise, `import optuna` is slowed down by importing all submodules and
> dependencies even if not required.
> Within this project's usage, importlib override this module's attribute on the first
> access and the imported submodule is directly accessed from the second access.
