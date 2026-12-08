# Jupyter notebooks

From the repository root, create the environment and register its kernel.

```sh
uv sync --project notebooks --locked
notebooks/.venv/bin/python -m ipykernel install --user --name jupyter-notebooks --display-name "Python (jupyter-notebooks)"
```

If VS Code remembers a previous selection, use **Select Kernel → Jupyter Kernel → Python (jupyter-notebooks)**.
