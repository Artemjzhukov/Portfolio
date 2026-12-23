# 50 Startups

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat&logo=python&logoColor=white)
![Sklearn](https://img.shields.io/badge/scikit--learn-F7931E?style=flat&logo=scikit-learn&logoColor=white)
![Pandas](https://img.shields.io/badge/Pandas-150458?style=flat&logo=pandas&logoColor=white)


Predict startup profit based on spending patterns and company characteristics.
Use the predictions to identify potentially high-profit startups.

**Dataset:**
ID - startup ID  
R&D Spend - how much each startup spends on Research and Development  
Administration - how much they spend on Administration cost  
Marketing Spend - how much they spend on Marketing  
State - which state the startup is based in  
Category - which business category the startup belong to  
Profit - the profit made by the startup  

**Questions:**    
Predict which companies to invest for maximizing profit (choose model with the best score; create predictions; choose companies)  

**Steps Overview:**
 
Import libraries and load data.  
Explore the data to understand its structure and identify issues like missing values.  
Preprocess: Handle missing values, encode categories, scale features.  
Build and evaluate models.  
Compare results and select the best model.  
Predict on test data and identify top companies.  
Suggest further checks.  

We have comparison of two models: Linear Regression and Gradient Boosting Regressor 

**Result**: On the 30% holdout (15 rows) the **Gradient Boosting Regressor** scores **$R^2$ = 0.7936**.
The often-quoted **0.9397** is **in-sample**: it is computed on all 50 rows the model was fitted on,
so it measures fit, not generalization. Linear Regression scores 0.8140 on the same 15-row holdout,
i.e. at this sample size the two models are within noise of each other.

[Jupyter Notebook](50_startups.ipynb#project-conclusion)

![Final Results](LRvsGB.png)

## Project Conclusion

Model Performance: The Gradient Boosting Regressor (using all features) is the model the notebook recommends, but the honest reading of the committed outputs is that the headline $R^2$ ~0.94 is **in-sample** (`GBMetrics1`, computed on all 50 rows). On the 30% holdout of 15 rows the same model scores **$R^2$ = 0.7936** (RMSE ~16.8K), and Linear Regression scores **0.8140** on that same holdout. With 15 test rows that is not enough data to rank the two models, only enough to show they are close; the in-sample comparison (GB 0.9397 vs LR 0.8213) is what favours boosting, and cross-validation is the missing step.  

Feature Impact: Removing 'Administration' did not drastically improve the model, suggesting the tree-based model was already effectively handling the low-importance feature.  

Business Insight: The analysis confirms that R&D Spend is the most critical predictor of startup success.  
Investors looking to maximize profit should prioritize companies with high R&D and Marketing budgets, regardless of their Administrative costs or State location.

### Future work

- Analyze multicollinearity using VIF
- Perform statistical significance testing
- Investigate feature importance in greater detail
- Evaluate additional ensemble models
- Apply cross-validation for more robust performance estimates

## Installation

```bash
pip install -r requirements.txt
```

## Run

Open `50_startups.ipynb` and run all cells.