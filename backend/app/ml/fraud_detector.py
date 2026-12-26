"""Fraud detection model and inference."""
import joblib
import numpy as np
import pandas as pd
from typing import Dict, Any, Optional, Tuple
import json
import time
from pathlib import Path
import logging

from app.ml.feature_engineering import FeatureEngineer

logger = logging.getLogger(__name__)


class RuleBasedScorer:
    """Deterministic fallback scorer (no ML libraries or model file needed).

    Lets the whole stack run and be smoke-tested anywhere. Weighted sum of
    the riskiest signals, squashed to a probability. Weights align with
    FeatureEngineer.get_feature_names() order via feature_importances_.
    """

    # feature_name -> (weight, normalizer)
    _SIGNALS = {
        "amount_log": (0.22, 8.0),
        "is_night": (0.14, 1.0),
        "transactions_24h": (0.16, 10.0),
        "amount_ratio_7d_avg": (0.20, 5.0),
        "location_change": (0.12, 1.0),
        "unusual_merchant": (0.10, 1.0),
        "has_device_id": (-0.06, 1.0),
        "has_ip_address": (-0.04, 1.0),
    }

    def __init__(self, feature_names):
        self.feature_names = feature_names
        self.feature_importances_ = np.array([
            abs(self._SIGNALS.get(name, (0.0, 1.0))[0]) for name in feature_names
        ])

    def predict_proba(self, feature_vector):
        features = dict(zip(self.feature_names, np.asarray(feature_vector)[0]))
        score = 0.05
        for name, (weight, normalizer) in self._SIGNALS.items():
            value = float(features.get(name, 0.0) or 0.0)
            score += weight * min(value / normalizer, 1.5)
        probability = float(min(max(score, 0.001), 0.999))
        return np.array([[1.0 - probability, probability]])


class FraudDetector:
    """Fraud detection model with explainability."""
    
    def __init__(self, model_path: str, feature_metadata_path: Optional[str] = None):
        """
        Initialize fraud detector.
        
        Args:
            model_path: Path to trained model file
            feature_metadata_path: Path to feature metadata JSON
        """
        self.model_path = model_path
        self.model = None
        self.feature_engineer = FeatureEngineer(feature_metadata_path)
        self.feature_names = self.feature_engineer.get_feature_names()
        metadata = self.feature_engineer.feature_metadata or {}
        self.model_version = str(metadata.get("model_version", "1.0.0"))
        self.model_source = "none"
        self._load_model()
    
    def _load_model(self):
        """Load the trained model from disk."""
        try:
            model_file = Path(self.model_path)
            if model_file.exists():
                self.model = joblib.load(model_file)
                self.model_source = "trained"
                logger.info(f"Model loaded from {self.model_path}")
            else:
                logger.warning(f"Model file not found at {self.model_path}. Using dummy model.")
                self._create_dummy_model()
        except Exception as e:
            logger.error(f"Error loading model: {e}. Using dummy model.")
            self._create_dummy_model()
    
    def _create_dummy_model(self):
        """Synthetic-data model for development/testing.

        Falls back to a deterministic rule-based scorer if scikit-learn
        is unavailable, so predictions never hard-fail locally.
        """
        try:
            from sklearn.ensemble import RandomForestClassifier
            from sklearn.datasets import make_classification

            X, y = make_classification(
                n_samples=1000, n_features=len(self.feature_names),
                n_informative=10, random_state=42,
            )
            self.model = RandomForestClassifier(n_estimators=100, random_state=42)
            self.model.fit(X, y)
            self.model_source = "synthetic_dummy"
            logger.info("Dummy model created for development")
        except Exception as exc:
            logger.warning(f"Dummy model unavailable ({exc}); using rule-based scorer")
            self.model = RuleBasedScorer(self.feature_names)
            self.model_source = "rule_based"
    
    def predict(
        self, 
        transaction: Dict[str, Any], 
        user_history: Optional[pd.DataFrame] = None,
        threshold: float = 0.5,
        include_explainability: bool = True
    ) -> Dict[str, Any]:
        """
        Predict fraud probability for a transaction.
        
        Args:
            transaction: Transaction data dictionary
            user_history: Optional DataFrame of user's historical transactions
            threshold: Fraud detection threshold
            include_explainability: Whether to compute SHAP values
            
        Returns:
            Dictionary with prediction results and explainability
        """
        start_time = time.time()
        
        features_dict = self.feature_engineer.extract_features(transaction, user_history)
        feature_vector = np.array([features_dict.get(name, 0.0) for name in self.feature_names]).reshape(1, -1)
        
        fraud_probability = float(self.model.predict_proba(feature_vector)[0, 1])
        is_fraud = fraud_probability >= threshold
        
        inference_time_ms = (time.time() - start_time) * 1000
        
        result = {
            'fraud_probability': fraud_probability,
            'is_fraud': is_fraud,
            'threshold': threshold,
            'model_version': self.model_version,
            'inference_time_ms': inference_time_ms,
            'features': features_dict,
        }
        
        if include_explainability:
            try:
                shap_values, feature_contributions = self._compute_explainability(
                    feature_vector, features_dict
                )
                result['shap_values'] = shap_values
                result['feature_contributions'] = feature_contributions
            except Exception as e:
                logger.warning(f"Error computing explainability: {e}")
                result['shap_values'] = {}
                result['feature_contributions'] = {}
        
        return result
    
    def _compute_explainability(
        self, 
        feature_vector: np.ndarray, 
        features_dict: Dict[str, float]
    ) -> Tuple[Dict[str, float], Dict[str, Dict[str, Any]]]:
        """
        Compute SHAP values for model explainability.
        
        Args:
            feature_vector: Feature vector for the transaction
            features_dict: Dictionary of feature names and values
            
        Returns:
            Tuple of (shap_values_dict, feature_contributions_dict)
        """
        try:
            import shap
            
            if not isinstance(self.model, RuleBasedScorer):
                explainer = shap.TreeExplainer(self.model)
                shap_values = explainer.shap_values(feature_vector)
                
                if isinstance(shap_values, list):
                    shap_values = shap_values[1]
                shap_values = np.asarray(shap_values)
                if shap_values.ndim == 3:
                    # (samples, features, classes) -> positive class
                    shap_values = shap_values[:, :, 1]
                
                shap_dict = {
                    name: float(val) 
                    for name, val in zip(self.feature_names, shap_values[0])
                }
            else:
                raise RuntimeError("rule-based scorer: use local explainability")
            
            feature_contributions = {}
            sorted_features = sorted(shap_dict.items(), key=lambda x: abs(x[1]), reverse=True)
            
            for feature_name, shap_value in sorted_features[:10]:
                feature_value = features_dict.get(feature_name, 0.0)
                feature_contributions[feature_name] = {
                    'shap_value': shap_value,
                    'feature_value': feature_value,
                    'contribution': 'increases' if shap_value > 0 else 'decreases',
                    'impact': abs(shap_value)
                }
            
            return shap_dict, feature_contributions
            
        except Exception as exc:
            # SHAP missing or incompatible with this model: local
            # feature-importance explainability keeps the API shape intact.
            logger.warning(f"SHAP unavailable ({exc}), using feature importance")
            if hasattr(self.model, 'feature_importances_'):
                importances = self.model.feature_importances_
                shap_dict = {
                    name: float(imp) 
                    for name, imp in zip(self.feature_names, importances)
                }
            else:
                shap_dict = {name: 0.0 for name in self.feature_names}
            
            feature_contributions = {
                name: {
                    'shap_value': val,
                    'feature_value': features_dict.get(name, 0.0),
                    'contribution': 'increases' if val > 0 else 'decreases',
                    'impact': abs(val)
                }
                for name, val in sorted(shap_dict.items(), key=lambda kv: abs(kv[1]), reverse=True)[:10]
            }
            
            return shap_dict, feature_contributions

