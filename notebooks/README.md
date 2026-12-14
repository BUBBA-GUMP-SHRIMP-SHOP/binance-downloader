# Jupyter notebooks

From the repository root, create the environment and register its kernel.

```sh
uv sync --project notebooks --locked
notebooks/.venv/bin/python -m ipykernel install --user --name jupyter-notebooks --display-name "Python (jupyter-notebooks)"
```

If VS Code remembers a previous selection, use **Select Kernel → Jupyter Kernel → Python (jupyter-notebooks)**.

## Saved KNN pipeline

Run from `notebooks/` with the locked environment. The training cell in
`knn.ipynb` replaces `models/btcusdt-knn-n6-m4-w5.joblib` with the fitted
scaler and regressor for negative-direction samples. KNN stores training
examples in the model. Only load trusted joblib files.

To predict without the training CSV, pass a DataFrame named `rows` with
the seven input columns `low_0` through `low_6` in the training units.

```python
from kline_opportunity_extractor.knn import load_knn_regressor

model = load_knn_regressor()
log10_pain = model.predict(rows.loc[:, model.feature_names_in_])
```

Outside the notebook directory, pass the model file path to
`load_knn_regressor(path)`. The evaluation cells still require the holdout
data from the training cell.
