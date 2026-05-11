"""
DermaScan Backend — Flask API for skin lesion classification
Loads the TargetedEnsemble model (two Keras/ResNet50 experts)
and serves predictions via REST API.
"""

import os
import sys

# Fix Windows console encoding for UTF-8 output
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

import io
import json
import pickle
import tempfile
import zipfile
import numpy as np
from flask import Flask, request, jsonify
from flask_cors import CORS
from PIL import Image
import tensorflow as tf
import tf_keras

# ── Monkey-patch Keras 3 unpickle to use tf_keras ──────────────────────────
# The model was saved with Keras 3 (pickle -> .keras zip), but tf_keras 
# (Keras 2) can't directly deserialize Keras 3 config format.
# Solution: intercept unpickling, rebuild model with tf_keras Functional API,
# and load weights by name from the embedded .h5 file.
import keras.src.saving.keras_saveable as _ksave

_expert_counter = [0]

def _build_expert():
    """Build the expert model architecture using tf_keras Functional API."""
    base_model = tf_keras.applications.ResNet50(
        weights=None,
        include_top=False,
        input_shape=(224, 224, 3)
    )
    base_model.trainable = False
    
    x = base_model.output
    x = tf_keras.layers.GlobalAveragePooling2D()(x)
    x = tf_keras.layers.Dropout(0.3)(x)
    x = tf_keras.layers.Dense(256, activation="relu")(x)
    x = tf_keras.layers.Dropout(0.3)(x)
    x = tf_keras.layers.Dense(128, activation="relu")(x)
    output = tf_keras.layers.Dense(7, activation="softmax")(x)
    
    return tf_keras.Model(inputs=base_model.input, outputs=output)


@classmethod
def _patched_unpickle(cls, bytesio):
    """Custom unpickle: rebuild model + load trained weights from .keras zip."""
    bytesio.seek(0)
    data = bytesio.read()
    _expert_counter[0] += 1
    idx = _expert_counter[0]
    
    # Extract weight file from the .keras zip
    bio = io.BytesIO(data)
    zf = zipfile.ZipFile(bio, "r")
    weight_files = [n for n in zf.namelist() if n.endswith(".weights.h5")]
    
    # Build model and load weights
    model = _build_expert()
    
    if weight_files:
        wdata = zf.read(weight_files[0])
        tmp_w = os.path.join(tempfile.gettempdir(), "_scan_w%d.h5" % idx)
        with open(tmp_w, "wb") as f:
            f.write(wdata)
        model.load_weights(tmp_w, by_name=True)
        os.remove(tmp_w)
        print("[OK] Expert%d: weights loaded (%d bytes)" % (idx, len(wdata)))
    
    zf.close()
    return model

_ksave.KerasSaveable._unpickle_model = _patched_unpickle


# ── Configuration ───────────────────────────────────────────────────────────
MODEL_DIR = os.path.join(os.path.dirname(__file__), "model")
MODEL_PATH = os.path.join(MODEL_DIR, "targeted_ensemble.pkl")
INFO_PATH = os.path.join(MODEL_DIR, "ensemble_info.json")

# HAM10000 class order (standard alphabetical used by most training scripts)
CLASS_NAMES = ["akiec", "bcc", "bkl", "df", "mel", "nv", "vasc"]
IMG_SIZE = (224, 224)

app = Flask(__name__)
CORS(app)  # Allow requests from Expo dev server


# ── Custom class stub for unpickling ────────────────────────────────────────
class TargetedEnsemble:
    """Stub class for unpickling the trained ensemble model."""
    def __init__(self):
        self.expert1 = None
        self.expert2 = None


# ── Model Loading ───────────────────────────────────────────────────────────
def load_model():
    """Load the ensemble model and metadata from disk."""
    print("[*] Loading TargetedEnsemble model...")

    import __main__
    __main__.TargetedEnsemble = TargetedEnsemble

    with open(MODEL_PATH, "rb") as f:
        ensemble = pickle.load(f)

    with open(INFO_PATH, "r") as f:
        info = json.load(f)

    print("[OK] Ensemble loaded! Expert1: %s, Expert2: %s" % (
        type(ensemble.expert1).__name__, type(ensemble.expert2).__name__))
    print("[STATS] Model accuracy: %.2f%%" % (info["accuracy"] * 100))
    return ensemble, info


# ── Image Preprocessing ────────────────────────────────────────────────────
def preprocess_image(image_bytes):
    """
    Preprocess a dermoscopy image for ResNet50 inference.
    - Resize to 224x224
    - Convert to RGB
    - Apply ResNet50 preprocessing (caffe-mode BGR mean subtraction)
    """
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    img = img.resize(IMG_SIZE, Image.LANCZOS)
    arr = np.array(img, dtype=np.float32)
    arr = tf_keras.applications.resnet50.preprocess_input(arr)
    return np.expand_dims(arr, axis=0)  # (1, 224, 224, 3)


# ── Ensemble Prediction Logic ──────────────────────────────────────────────
def predict_ensemble(ensemble, info, image_bytes):
    """
    Run both experts on the image and apply ensemble rules.
    Returns a dict with sorted predictions for all 7 classes.
    """
    img = preprocess_image(image_bytes)

    preds1 = ensemble.expert1.predict(img, verbose=0)[0]  # shape: (7,)
    preds2 = ensemble.expert2.predict(img, verbose=0)[0]  # shape: (7,)

    class1 = int(np.argmax(preds1))
    conf1 = float(np.max(preds1))
    class2 = int(np.argmax(preds2))
    conf2 = float(np.max(preds2))

    # Apply ensemble rules from ensemble_info.json
    final_class = class2
    final_conf = conf2
    rule_applied = "default (expert2)"

    # Rule: BCC override
    if class1 == CLASS_NAMES.index("bcc") and conf1 > 0.68:
        final_class = CLASS_NAMES.index("bcc")
        final_conf = conf1
        rule_applied = "bcc"

    # Rule: Melanoma consensus
    if (class2 == CLASS_NAMES.index("mel") and conf2 < 0.8
            and class1 == CLASS_NAMES.index("mel")):
        final_class = CLASS_NAMES.index("mel")
        final_conf = max(conf1, conf2)
        rule_applied = "melanoma"

    # Rule: AKIEC consensus
    if (class2 == CLASS_NAMES.index("akiec") and conf2 < 0.8
            and class1 == CLASS_NAMES.index("akiec")):
        final_class = CLASS_NAMES.index("akiec")
        final_conf = max(conf1, conf2)
        rule_applied = "akiec"

    # Combined probabilities (weighted average)
    combined_probs = (preds1 * 0.4 + preds2 * 0.6).tolist()

    # Ensure final_class is on top after rule override
    if np.argmax(combined_probs) != final_class:
        combined_probs[final_class] = max(combined_probs) + 0.01

    # Normalize to sum to 1
    total = sum(combined_probs)
    combined_probs = [p / total for p in combined_probs]

    # Build sorted predictions
    predictions = []
    for class_name, prob in zip(CLASS_NAMES, combined_probs):
        predictions.append({"code": class_name, "confidence": round(prob, 6)})
    predictions.sort(key=lambda x: x["confidence"], reverse=True)

    return {
        "predictions": predictions,
        "top_class": CLASS_NAMES[final_class],
        "top_confidence": round(final_conf, 6),
        "rule_applied": rule_applied,
        "expert1_class": CLASS_NAMES[class1],
        "expert1_confidence": round(conf1, 6),
        "expert2_class": CLASS_NAMES[class2],
        "expert2_confidence": round(conf2, 6),
        "model_accuracy": info.get("accuracy", 0),
    }


# ── Load model at startup ──────────────────────────────────────────────────
print("=" * 60)
print("  DermaScan API -- Starting up...")
print("=" * 60)
ensemble_model, ensemble_info = load_model()


# ── Routes ──────────────────────────────────────────────────────────────────
@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    return jsonify({
        "status": "ok",
        "model_loaded": ensemble_model is not None,
        "accuracy": ensemble_info.get("accuracy", 0),
        "classes": CLASS_NAMES,
    })


@app.route("/predict", methods=["POST"])
def predict():
    """
    Predict skin lesion type from an uploaded image.
    Expects: multipart/form-data with field 'image'
    Returns: JSON with predictions sorted by confidence
    """
    if "image" not in request.files:
        return jsonify({"error": "No image file provided. Send a 'image' field."}), 400

    file = request.files["image"]
    if file.filename == "":
        return jsonify({"error": "Empty filename."}), 400

    try:
        image_bytes = file.read()
        result = predict_ensemble(ensemble_model, ensemble_info, image_bytes)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": "Prediction failed: %s" % str(e)}), 500


# ── Main ────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
