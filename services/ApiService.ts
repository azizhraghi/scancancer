/**
 * DermaScan — API Service
 * Connects the mobile app to the Flask prediction backend.
 */

import { Platform } from 'react-native';

// ── Backend URL Configuration ──────────────────────────────────────────────
// For Expo dev: Android emulator uses 10.0.2.2, iOS simulator uses localhost
// For physical devices: use your computer's local IP address
const getBaseUrl = (): string => {
  // Using local network IP so physical devices on the same Wi-Fi can connect
  return 'http://192.168.0.155:5000';
};

const API_BASE = getBaseUrl();

// ── Types ──────────────────────────────────────────────────────────────────
export interface APIPrediction {
  code: string;
  confidence: number;
}

export interface PredictionResponse {
  predictions: APIPrediction[];
  top_class: string;
  top_confidence: number;
  rule_applied: string;
  expert1_class: string;
  expert1_confidence: number;
  expert2_class: string;
  expert2_confidence: number;
  model_accuracy: number;
}

export interface HealthResponse {
  status: string;
  model_loaded: boolean;
  accuracy: number;
  classes: string[];
}

// ── API Methods ────────────────────────────────────────────────────────────

/**
 * Check if the backend is running and the model is loaded.
 */
export async function checkHealth(): Promise<HealthResponse> {
  const response = await fetch(`${API_BASE}/health`, {
    method: 'GET',
    headers: { 'Accept': 'application/json' },
  });

  if (!response.ok) {
    throw new Error(`Health check failed: ${response.status}`);
  }

  return response.json();
}

/**
 * Send a dermoscopy image to the backend for classification.
 * 
 * @param imageUri - Local URI of the image (from camera or gallery)
 * @returns Prediction results with all 7 class probabilities
 */
export async function predictImage(imageUri: string): Promise<PredictionResponse> {
  const formData = new FormData();

  // Create the file object for upload
  const filename = imageUri.split('/').pop() || 'scan.jpg';
  const match = /\.(\w+)$/.exec(filename);
  const type = match ? `image/${match[1]}` : 'image/jpeg';

  formData.append('image', {
    uri: imageUri,
    name: filename,
    type: type,
  } as any);

  const response = await fetch(`${API_BASE}/predict`, {
    method: 'POST',
    body: formData,
    headers: {
      'Accept': 'application/json',
      // Don't set Content-Type — fetch will set it with the boundary
    },
  });

  if (!response.ok) {
    const errorBody = await response.text();
    throw new Error(`Prediction failed (${response.status}): ${errorBody}`);
  }

  return response.json();
}

/**
 * Check if the backend is reachable (quick connectivity test).
 */
export async function isBackendAvailable(): Promise<boolean> {
  try {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 3000);

    const response = await fetch(`${API_BASE}/health`, {
      method: 'GET',
      signal: controller.signal,
    });

    clearTimeout(timeout);
    return response.ok;
  } catch {
    return false;
  }
}
