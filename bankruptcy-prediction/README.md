![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat&logo=python&logoColor=white)
![Sklearn](https://img.shields.io/badge/scikit--learn-F7931E?style=flat&logo=scikit-learn&logoColor=white)
![CatBoost](https://img.shields.io/badge/CatBoost-FFB800?style=flat&logo=xgboost&logoColor=white)

![Status](https://img.shields.io/badge/Status-Completed-success)

## 📊 Dataset
* **Source:** Taiwan Economic Journal (1999-2009).
* **Target:** `Bankrupt?` (0 = Healthy, 1 = Bankrupt).
* **Features:** 95 numerical financial ratios (ROA, Debt Ratio, Turnover, etc.).
* **Imbalance:** Only 3.2% of companies are bankrupt. 

[Company Bankruptcy Prediction](https://www.kaggle.com/datasets/fedesoriano/company-bankruptcy-prediction).

# 📉 Corporate Bankruptcy Prediction & Feature Selection
Goal: Develop a machine learning model to predict company bankruptcy based on 95 financial ratios.

## 📖 Project Overview
Predicting corporate bankruptcy is a high-stakes classification problem characterized by extreme class imbalance. This project focuses on **Feature Selection** strategy: how far 95 financial ratios can be reduced while keeping model quality, and what that reduction costs in ROC-AUC.

Challenge: The dataset is highly imbalanced (only ~3% of companies are bankrupt).  
A naive model predicting "healthy" for everyone would achieve 97% accuracy but fail to identify risk.  
Therefore, we prioritize ROC-AUC, Recall (catching bankruptcies), and F1-Score.

### Feature Selection Strategy
We benchmarked three different approaches to dimensionality reduction:
* **Filter Method (SelectKBest):** Statistical selection (ANOVA). Fast, but ignores feature interactions. Optimal `k` from the grid search: **18**.
* **Wrapper Method (SFS):** Sequential Forward Selection. Finds interactions, but computationally heavy. Optimal subset: **5** features.
* **Embedded Method (Lasso L1):** Selecting features via regularization coefficients.
    * *Result:* Reduced dimensions from **95 $\to$ 31** features.

## 📈 Key Results

All figures are test-set values printed by the committed notebook output.

| Strategy | Model | ROC-AUC | Recall |
| :--- | :--- | :---: | :---: |
| **All Features** | Baseline (LogReg, 95 feats) | 0.6477 | 0.4432 |
| **Filter Selection** | LogReg + KBest (18 feats) | 0.9298 | 0.8750 |
| **Wrapper Selection** | LogReg + SFS (5 feats) | 0.8672 | 0.4432 |
| **Embedded Selection** | CatBoost (31 feats, tuned) | 0.9419 | 0.1591 |
| **All Features** | CatBoost (all 95 feats) | **0.9509** | 0.1818 |

Recall is at the default 0.5 probability cut-off, and for the tree models it is the weak spot: they
rank risky companies well (ROC-AUC) but stay conservative, so the decision threshold has to be
lowered before use. PR-AUC for the two CatBoost rows is 0.4371 (31 feats) and 0.4851 (all 95).

## 💡 Business Conclusion
1.  **Feature selection is what makes the linear models competitive, not what beats boosting:** cutting 95 ratios to 31 with Lasso L1 (and to 18 with KBest) lifted logistic regression from **0.6477 to 0.9298** ROC-AUC. Gradient boosting did better on the full set: **0.9509** with all 95 features against **0.9419** on the 31 selected ones. The reduced set therefore buys interpretability and cheaper inference for about 0.009 ROC-AUC, not the top score.
2.  **Top Predictors:** The analysis highlighted **Net Income to Total Assets**, **Debt Ratio**, and **Net Worth/Assets** as the most critical indicators of solvency.
3.  **Recommendation:** The **CatBoost** model on the full feature set is the recommended model (highest ROC-AUC, 0.9509). The 31-feature variant is the fallback when explainability and inference cost matter more than the last ~0.01 of AUC.

## Installation

```bash
pip install -r requirements.txt
```

## Run

Open `Bancrupcy_features_selection.ipynb` and run all cells.

## Next steps
- tune CatBoost with `scoring='average_precision'`,  
- try `scale_pos_weight` [5, 10, 20] or `auto_class_weights='Balanced'`;  
- compare `border_count` 128 against 254;  
- score with `eval_metric='PRAUC'`;  
- drop the `iterations=2000` cap and let `early_stopping_rounds=100` decide.

