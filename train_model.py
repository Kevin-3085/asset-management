import pandas as pd
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import Pipeline
from sklearn.compose import ColumnTransformer
import joblib
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "asset_life_model.pkl")

def train_and_save_model():
    print("Generating synthetic data for AI Model...")
    # Synthetic Data
    data = [
        # asset_name, category_id (1: IT, 2: Vehicle, 3: Furniture, 4: Machinery), useful_life
        ("Dell XPS 15 Laptop", 1, 4),
        ("MacBook Pro 16", 1, 5),
        ("Cisco Router 9000", 1, 6),
        ("Office Desk Wood", 3, 10),
        ("Ergonomic Chair", 3, 8),
        ("Ford Transit Van", 2, 7),
        ("Toyota Corolla", 2, 8),
        ("Industrial HC Generator", 4, 15),
        ("Heavy Duty Forklift", 4, 12),
        ("Conference Table", 3, 10),
        ("Lenovo ThinkPad", 1, 4),
        ("Network Switch 48-port", 1, 6),
        ("Delivery Truck Large", 2, 10),
        ("Manufacturing Press", 4, 20),
    ]

    # create a robust dataset by duplicating and adding some noise
    expanded_data = []
    for _ in range(20):
        for name, cat_id, life in data:
            # slightly alter the life randomly by +/- 1 year occasionally for robustness
            noise = np.random.choice([-1, 0, 1])
            new_life = max(1, life + noise if np.random.rand() > 0.7 else life)
            expanded_data.append((name, cat_id, new_life))
            
    df = pd.DataFrame(expanded_data, columns=["asset_name", "category_id", "useful_life"])

    # Build a pipeline: Text feature extraction for name, pass through for category_id
    column_transformer = ColumnTransformer(
        [
            ("name_tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=50), "asset_name"),
            ("cat_passthrough", "passthrough", ["category_id"])
        ]
    )

    model = Pipeline([
        ("preprocessor", column_transformer),
        ("regressor", RandomForestRegressor(n_estimators=50, random_state=42))
    ])

    print("Training Random Forest Regressor...")
    model.fit(df[["asset_name", "category_id"]], df["useful_life"])

    print(f"Saving model to {MODEL_PATH}...")
    joblib.dump(model, MODEL_PATH)
    print("Model saved successfully. The AI integration is ready!")

if __name__ == "__main__":
    train_and_save_model()
