import pandas as pd
import numpy as np

import matplotlib.pyplot as plt
import seaborn as sns

import joblib#Imports the joblib library, which is commonly used in Python for saving (serializing) and loading large Python objects efficiently—most notably trained machine learning models (scikit-learn models) to disk.
import time
import warnings
warnings.filterwarnings("ignore")

from sklearn.model_selection import StratifiedGroupKFold, RandomizedSearchCV, cross_val_predict
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder
from sklearn.impute import SimpleImputer
from sklearn.ensemble import RandomForestClassifier

from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    roc_auc_score,
    average_precision_score,
    confusion_matrix,
    classification_report
)

print("Libraries imported successfully!")
df = pd.read_csv("diabetic_data.csv")
mapping = pd.read_csv("IDS_mapping.csv")

print("Dataset loaded successfully!")
print("Dataset shape:", df.shape)
print(df.head())
print("Rows:", df.shape[0])
print("Columns:", df.shape[1])

print("\\nColumn names:")
print(df.columns.tolist())

print("\\nDataset information:")
df.info()
print(df.head(10))
print(df.describe(include="all").T)
df.replace("?", np.nan, inplace=True)

# Remove encounters where the patient died: they cannot be readmitted,
# so they would teach the model a fake "easy" rule.
# 11 = Expired, 19/20/21 = Expired (Medicaid hospice codes) — see IDS_mapping.csv
EXPIRED_IDS = [11, 19, 20, 21]
before = len(df)
df = df[~df["discharge_disposition_id"].isin(EXPIRED_IDS)].reset_index(drop=True)
print(f"Removed {before - len(df)} encounters of deceased patients; {len(df)} remain.")

missing_values = df.isnull().sum()
missing_values = missing_values[missing_values > 0].sort_values(ascending=False)

print("Missing values by column:")
print(missing_values.to_frame("Missing count"))
missing_percentage = (df.isnull().sum() / len(df)) * 100
missing_percentage = missing_percentage[missing_percentage > 0].sort_values(ascending=False)

print(missing_percentage.to_frame("Missing percentage"))

plt.figure(figsize=(12, 6))
missing_percentage.plot(kind="bar")
plt.title("Missing Values Percentage")
plt.xlabel("Features")
plt.ylabel("Missing Percentage")
plt.xticks(rotation=75)
plt.tight_layout()
plt.show()
print("Duplicate records:", df.duplicated().sum())

print("\\nReadmission counts:")
print(df["readmitted"].value_counts())

print("\\nReadmission percentages:")
print((df["readmitted"].value_counts(normalize=True) * 100).round(2))
plt.figure(figsize=(7, 5))
sns.countplot(data=df, x="readmitted", order=["NO", ">30", "<30"])
plt.title("Original Readmission Distribution")
plt.xlabel("Readmission category")
plt.ylabel("Number of encounters")
plt.show()
df["target"] = (df["readmitted"] == "<30").astype(int)

print(df["target"].value_counts())
print("\\nTarget percentages:")
print((df["target"].value_counts(normalize=True) * 100).round(2))

sns.countplot(data=df, x="target")
plt.title("30-Day Readmission Distribution")
plt.xlabel("0 = No recorded readmission within 30 days, 1 = Readmitted within 30 days")
plt.ylabel("Number of encounters")
plt.show()
df["total_previous_visits"] = (
    df["number_outpatient"] +
    df["number_emergency"] +
    df["number_inpatient"]
)

df["has_previous_admission"] = (
    df["number_inpatient"] > 0
).astype(int)

print(df[
    [
        "number_outpatient",
        "number_emergency",
        "number_inpatient",
        "total_previous_visits",
        "has_previous_admission"
    ]
].head())

# --- Diagnosis grouping -------------------------------------------------------
# diag_1/2/3 each have hundreds of raw ICD-9 codes. Grouping them into ICD chapters
# gives the same ROC-AUC with far fewer one-hot columns.
def icd9_group(code):
    if pd.isna(code):
        return "Unknown"
    code = str(code)
    if code[0] in ("V", "E"):
        return "Other"
    value = float(code)
    if 390 <= value <= 459 or value == 785:
        return "Circulatory"
    if 460 <= value <= 519 or value == 786:
        return "Respiratory"
    if 520 <= value <= 579 or value == 787:
        return "Digestive"
    if int(value) == 250:
        return "Diabetes"
    if 800 <= value <= 999:
        return "Injury"
    if 710 <= value <= 739:
        return "Musculoskeletal"
    if 580 <= value <= 629 or value == 788:
        return "Genitourinary"
    if 140 <= value <= 239:
        return "Neoplasms"
    return "Other"

for col in ["diag_1", "diag_2", "diag_3"]:
    df[col + "_grp"] = df[col].map(icd9_group)

# --- Medication summary features ----------------------------------------------
# The 23 individual drug columns add no predictive value on their own (many are
# almost always "No"), so they are replaced by two count features.
medication_columns = [
    "metformin", "repaglinide", "nateglinide", "chlorpropamide", "glimepiride",
    "acetohexamide", "glipizide", "glyburide", "tolbutamide", "pioglitazone",
    "rosiglitazone", "acarbose", "miglitol", "troglitazone", "tolazamide",
    "examide", "citoglipton", "insulin", "glyburide-metformin",
    "glipizide-metformin", "glimepiride-pioglitazone",
    "metformin-rosiglitazone", "metformin-pioglitazone"
]
df["n_meds_changed"] = df[medication_columns].isin(["Up", "Down"]).sum(axis=1)
df["n_meds_active"] = (df[medication_columns] != "No").sum(axis=1)

# --- ID columns are codes, not quantities -------------------------------------
# discharge_disposition_id is one of the strongest predictors (e.g. discharged to
# a skilled nursing facility vs home), so it is kept and treated as categorical.
for col in ["admission_type_id", "admission_source_id", "discharge_disposition_id"]:
    df[col] = df[col].astype(str)

columns_to_drop = [
    # identifiers / target
    "encounter_id",
    "patient_nbr",
    "readmitted",
    # mostly missing
    "weight",
    "payer_code",
    # replaced by the grouped versions
    "diag_1",
    "diag_2",
    "diag_3",
    # no measurable gain in ROC-AUC or recall (tested with patient-grouped CV)
    "race",
    "gender",
    "change",
    "diabetesMed",
    "A1Cresult",
    "max_glu_serum",
] + medication_columns

X = df.drop(columns=columns_to_drop + ["target"]).copy()
y = df["target"].copy()

# Keep patient IDs separately for patient-level splitting.
groups = df["patient_nbr"].copy()

print("Input feature shape:", X.shape)
print("Target shape:", y.shape)
print("Unique patients:", groups.nunique())
categorical_columns = X.select_dtypes(include=["object"]).columns.tolist()
numerical_columns = X.select_dtypes(include=["number"]).columns.tolist()

print("Numerical columns:")
print(numerical_columns)

print("\\nCategorical columns:")
print(categorical_columns)
numerical_pipeline = Pipeline(
    steps=[
        ("imputer", SimpleImputer(strategy="median"))
    ]
)

categorical_pipeline = Pipeline(
    steps=[
        ("imputer", SimpleImputer(strategy="constant", fill_value="Unknown")),
        # Categories seen fewer than 50 times are merged into one "infrequent" column.
        ("encoder", OneHotEncoder(handle_unknown="ignore", min_frequency=50))
    ]
)

preprocessor = ColumnTransformer(
    transformers=[
        ("num", numerical_pipeline, numerical_columns),
        ("cat", categorical_pipeline, categorical_columns)
    ]
)

print("Preprocessing pipeline created!")
splitter = StratifiedGroupKFold(
    n_splits=5,
    shuffle=True,
    random_state=42
)

train_idx, test_idx = next(splitter.split(X, y, groups=groups))

X_train = X.iloc[train_idx].copy()
X_test = X.iloc[test_idx].copy()
y_train = y.iloc[train_idx].copy()
y_test = y.iloc[test_idx].copy()

groups_train = groups.iloc[train_idx]
groups_test = groups.iloc[test_idx]

print("Training records:", len(X_train))
print("Testing records:", len(X_test))

print("\\nTraining target proportions:")
print(y_train.value_counts(normalize=True).sort_index())

print("\\nTesting target proportions:")
print(y_test.value_counts(normalize=True).sort_index())
# --- Hyperparameter tuning ----------------------------------------------------
# RandomizedSearchCV with patient-grouped CV on the TRAINING set only, scored by
# ROC-AUC. The search takes ~10 minutes, so it is off by default and the best
# parameters it found are hard-coded below. Set RUN_SEARCH = True to re-run it.
RUN_SEARCH = False

# Best result of a 30-candidate search (mean CV ROC-AUC = 0.678)
best_params = {
    "n_estimators": 300,
    "criterion": "entropy",
    "max_depth": None,
    "min_samples_split": 60,
    "min_samples_leaf": 5,
    "max_features": 0.1,
    "max_samples": 0.7,
}

tuning_cv = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=7)

if RUN_SEARCH:
    search_pipeline = Pipeline(
        steps=[
            ("preprocessor", preprocessor),
            ("classifier", RandomForestClassifier(
                class_weight="balanced_subsample", random_state=42, n_jobs=-1
            ))
        ]
    )
    param_distributions = {
        "classifier__n_estimators": [200, 300, 500],
        "classifier__max_depth": [6, 8, 10, 12, 15, None],
        "classifier__min_samples_leaf": [5, 10, 20, 40, 80],
        "classifier__min_samples_split": [10, 30, 60, 120],
        "classifier__max_features": ["sqrt", "log2", 0.1, 0.2, 0.3],
        "classifier__max_samples": [0.5, 0.7, None],
        "classifier__criterion": ["gini", "entropy"],
    }
    search = RandomizedSearchCV(
        search_pipeline,
        param_distributions,
        n_iter=30,
        scoring="roc_auc",
        cv=tuning_cv,
        random_state=0,
        n_jobs=1,
        verbose=1
    )
    start_time = time.time()
    search.fit(X_train, y_train, groups=groups_train)
    print("Search time:", round(time.time() - start_time, 1), "seconds")
    print("Best CV ROC-AUC:", round(search.best_score_, 4))

    best_params = {
        key.replace("classifier__", ""): value
        for key, value in search.best_params_.items()
    }

    display(
        pd.DataFrame(search.cv_results_)
        .sort_values("rank_test_score")[["mean_test_score", "std_test_score", "params"]]
        .head(10)
    )

print("Using parameters:", best_params)

random_forest = RandomForestClassifier(
    **best_params,
    class_weight="balanced_subsample",
    random_state=42,
    n_jobs=-1
)

rf_model = Pipeline(
    steps=[
        ("preprocessor", preprocessor),
        ("classifier", random_forest)
    ]
)

print("Random Forest pipeline created!")

# --- Decision threshold for recall --------------------------------------------
# The default 0.5 cut-off is too strict for this model. The threshold is chosen
# from out-of-fold predictions on the TRAINING set (the test set is never used),
# as the highest threshold that still gives at least TARGET_RECALL.
TARGET_RECALL = 0.70

oof_probability = cross_val_predict(
    rf_model, X_train, y_train,
    groups=groups_train, cv=tuning_cv, method="predict_proba"
)[:, 1]

candidate_thresholds = np.round(np.arange(0.05, 0.705, 0.005), 3)
meets_target = [
    t for t in candidate_thresholds
    if recall_score(y_train, (oof_probability >= t).astype(int)) >= TARGET_RECALL
]
decision_threshold = max(meets_target) if meets_target else 0.5

print("Out-of-fold ROC-AUC (train):", round(roc_auc_score(y_train, oof_probability), 4))
print("Chosen decision threshold:", decision_threshold)

start_time = time.time()

rf_model.fit(X_train, y_train)

training_time = time.time() - start_time

print("Training completed!")
print("Training time:", round(training_time, 2), "seconds")
rf_probability = rf_model.predict_proba(X_test)[:, 1]
rf_pred = (rf_probability >= decision_threshold).astype(int)

print("Predictions generated successfully!")
accuracy = accuracy_score(y_test, rf_pred)
precision = precision_score(y_test, rf_pred, zero_division=0)
recall = recall_score(y_test, rf_pred, zero_division=0)
f1 = f1_score(y_test, rf_pred, zero_division=0)
roc_auc = roc_auc_score(y_test, rf_probability)
pr_auc = average_precision_score(y_test, rf_probability)

# Specificity = recall of the "not readmitted" class: TN / (TN + FP)
specificity = recall_score(y_test, rf_pred, pos_label=0, zero_division=0)
# NPV = precision of the "not readmitted" class: TN / (TN + FN)
# i.e. when the model says "low risk", how often it is right.
npv = precision_score(y_test, rf_pred, pos_label=0, zero_division=0)
# Balanced accuracy = (recall + specificity) / 2. Unlike plain accuracy, it is not
# inflated by the large "not readmitted" class (~89% of encounters).
balanced_accuracy = balanced_accuracy_score(y_test, rf_pred)

print(f"RANDOM FOREST PERFORMANCE (threshold = {decision_threshold})")
print("-------------------------")
print("Accuracy:", round(accuracy, 4))
print("Balanced Accuracy:", round(balanced_accuracy, 4))
print("Precision (PPV):", round(precision, 4))
print("NPV:", round(npv, 4))
print("Recall (Sensitivity):", round(recall, 4))
print("Specificity:", round(specificity, 4))
print("F1 Score:", round(f1, 4))
print("ROC-AUC:", round(roc_auc, 4))
print("PR-AUC / Average Precision:", round(pr_auc, 4))
cm = confusion_matrix(y_test, rf_pred)

plt.figure(figsize=(7, 5))
sns.heatmap(
    cm,
    annot=True,
    fmt="d",
    cmap="Blues",
    xticklabels=["Not Readmitted", "Readmitted"],
    yticklabels=["Not Readmitted", "Readmitted"]
)
plt.title("Random Forest Confusion Matrix")
plt.xlabel("Predicted")
plt.ylabel("Actual")
plt.show()

print("Confusion matrix:")
print(cm)
print(
    classification_report(
        y_test,
        rf_pred,
        target_names=[
            "Not Readmitted Within 30 Days",
            "Readmitted Within 30 Days"
        ],
        zero_division=0
    )
)
feature_names = rf_model.named_steps["preprocessor"].get_feature_names_out()
importances = rf_model.named_steps["classifier"].feature_importances_

feature_importance = pd.DataFrame({
    "Feature": feature_names,
    "Importance": importances
}).sort_values("Importance", ascending=False)

display(feature_importance.head(20))
plt.figure(figsize=(10, 8))
sns.barplot(
    data=feature_importance.head(20),
    x="Importance",
    y="Feature"
)
plt.title("Random Forest — Top 20 Feature Importances")
plt.tight_layout()
plt.show()
# Attach actual labels, predictions and probabilities to test-set subgroup attributes.
# race/gender are no longer model inputs, so take them from the original dataframe.
subgroup_results = df.iloc[test_idx][["age", "gender", "race"]].copy()
subgroup_results["actual"] = y_test
subgroup_results["predicted"] = rf_pred
subgroup_results["probability"] = rf_probability

def subgroup_metrics(data, column, min_n=50):
    rows = []
    for group_value, part in data.groupby(column, dropna=False):
        if len(part) < min_n:
            continue

        rows.append({
            "Subgroup": str(group_value),
            "N": len(part),
            "Readmission prevalence": part["actual"].mean(),
            "Precision (class 1)": precision_score(
                part["actual"], part["predicted"], zero_division=0
            ),
            "Recall (class 1)": recall_score(
                part["actual"], part["predicted"], zero_division=0
            ),
            # Share of real readmissions the model missed (false negatives).
            "Missed (FN rate)": (
                ((part["actual"] == 1) & (part["predicted"] == 0)).sum()
                / max(int(part["actual"].sum()), 1)
            ),
            "F1 (class 1)": f1_score(
                part["actual"], part["predicted"], zero_division=0
            )
        })

    return pd.DataFrame(rows).sort_values("N", ascending=False)

for column in ["age", "gender", "race"]:
    print(f"\\nPerformance by {column}:")
    display(subgroup_metrics(subgroup_results, column))
    high_risk_profiles = X_test.copy()
high_risk_profiles["actual_30_day_readmission"] = y_test
high_risk_profiles["predicted_probability"] = rf_probability

high_risk_profiles = high_risk_profiles.sort_values(
    "predicted_probability",
    ascending=False
)

columns_to_display = [
    col for col in [
        "age",
        "gender",
        "race",
        "time_in_hospital",
        "number_inpatient",
        "number_emergency",
        "number_outpatient",
        "number_diagnoses",
        "num_medications",
        "actual_30_day_readmission",
        "predicted_probability"
    ]
    if col in high_risk_profiles.columns
]

display(high_risk_profiles[columns_to_display].head(20))
threshold_rows = []

for threshold in sorted({0.20, 0.30, 0.35, 0.40, 0.45, 0.50, 0.60, decision_threshold}):
    threshold_pred = (rf_probability >= threshold).astype(int)

    threshold_rows.append({
        "Threshold": threshold,
        "Accuracy": accuracy_score(y_test, threshold_pred),
        "Balanced Accuracy": balanced_accuracy_score(y_test, threshold_pred),
        "Precision": precision_score(y_test, threshold_pred, zero_division=0),
        "NPV": precision_score(y_test, threshold_pred, pos_label=0, zero_division=0),
        "Recall": recall_score(y_test, threshold_pred, zero_division=0),
        "Specificity": recall_score(y_test, threshold_pred, pos_label=0, zero_division=0),
        "F1": f1_score(y_test, threshold_pred, zero_division=0),
        "Flagged encounters": int(threshold_pred.sum())
    })

display(pd.DataFrame(threshold_rows).round(4))

# =============================================================================
# RISK TIERS — added after the model is trained. No new columns, no retraining.
# =============================================================================
# Instead of one yes/no threshold, patients are split into three tiers so that
# expensive follow-up goes to the highest-risk patients, while the cheap
# "Medium" tier keeps false negatives low.
# Cut-offs are chosen on the TRAINING out-of-fold scores (oof_probability),
# never on the test set — same rule as the decision threshold.
# The tier sizes are policy settings: e.g. if the care team can only call 5% of
# patients, set HIGH_RISK_SHARE = 0.05 and rerun. The model stays the same.
HIGH_RISK_SHARE = 0.10                                   # top 10% of patients = High
high_cutoff = float(np.quantile(oof_probability, 1 - HIGH_RISK_SHARE))
medium_cutoff = float(decision_threshold)                # the existing yes/no threshold

def assign_tier(probability):
    """Turn a risk score into Low / Medium / High."""
    if probability >= high_cutoff:
        return "High"
    if probability >= medium_cutoff:
        return "Medium"
    return "Low"

ACTIONS = {
    "High":   "Nurse phone call within 48 h + clinic appointment within 7 days + medication review",
    "Medium": "SMS / app message: medication reminders, warning signs, number to call",
    "Low":    "Standard discharge instructions",
}

print(f"Tier cut-offs (from training data): Medium >= {medium_cutoff:.3f}, High >= {high_cutoff:.3f}")

# --- Check the tiers on the TEST set: does risk really rise from Low -> High? ---
tiers = pd.Series([assign_tier(p) for p in rf_probability], index=y_test.index)
tier_table = (pd.DataFrame({"tier": tiers, "actual": y_test})
              .groupby("tier")["actual"]
              .agg(patients="size", readmitted="sum", readmission_rate="mean")
              .reindex(["High", "Medium", "Low"]))
tier_table["share_of_patients"] = tier_table["patients"] / len(y_test)
tier_table["share_of_all_readmissions"] = tier_table["readmitted"] / y_test.sum()
tier_table["lift_vs_average"] = tier_table["readmission_rate"] / y_test.mean()
print("\nRisk tiers on the test set:")
display(tier_table.round(3))

# --- Save the model, threshold, tier cut-offs and actions in one file ---------
# The backend loads this file so it uses exactly the same cut-offs.
# Note: new data must go through the same feature engineering (diag grouping,
# medication counts, ID columns as strings) before calling predict_proba.
joblib.dump(
    {
        "model": rf_model,
        "threshold": decision_threshold,
        "tier_cutoffs": {"medium": medium_cutoff, "high": high_cutoff},
        "actions": ACTIONS,
    },
    "random_forest_readmission.pkl"
)
print("Random Forest pipeline saved successfully!")

# --- How a new patient is handled (this is what the backend will do) ---------
saved = joblib.load("random_forest_readmission.pkl")
loaded_rf_model = saved["model"]
loaded_threshold = saved["threshold"]
print("Saved model loaded successfully!")

for i in [0, 1, 2]:
    sample_patient = X_test.iloc[[i]]
    sample_probability = loaded_rf_model.predict_proba(sample_patient)[0, 1]
    sample_prediction = int(sample_probability >= loaded_threshold)
    tier = assign_tier(sample_probability)

    print(f"\nPatient {i}:")
    print("  Estimated probability of 30-day readmission:",
          round(sample_probability * 100, 2), "%")
    print("  Classification:",
          "Readmission within 30 days" if sample_prediction == 1
          else "No recorded readmission within 30 days")
    print(f"  Risk tier: {tier} -> {saved['actions'][tier]}")