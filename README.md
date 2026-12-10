# FADAN (فدّان) — Autonomous Agronomist Agent

An autonomous Egyptian agricultural advisor for smallholder farmers, combining real-time weather data, FAO-56 / FAO-33 agronomic calculations, and Gemini multimodal reasoning in a WhatsApp-style Arabic RTL interface with a live Judge Trace console.

## Features

- **Autonomous Tool-Calling Agent**: Computes exact irrigation volumes ($m^3$), preventive spray dosages (ml per 20L knapsack & tank count), and EGP financial loss vs. savings using FAO-56 / FAO-33 formulas (`backend/tools.py`).
- **Multimodal Leaf Diagnosis**: Upload a plant leaf photo to diagnose diseases or nutrient deficiencies with local crop & weather context (`POST /api/diagnose-leaf`).
- **Farmer Profiles**: Switch between 4 Egyptian smallholder profiles, including an unplanted land profile for seasonal crop recommendations.
- **Climate Crisis Simulator & Judge Trace**: Simulate `Normal`, `Heatwave (42.5°C)`, and `Late Blight Humidity (94% RH)` scenarios while inspecting every tool call and FAO output in the live console.

## Project Structure

```text
Fadan/
├── backend/
│   ├── agent.py          # Gemini tool-calling agent & key rotation
│   ├── main.py           # FastAPI server & static frontend mount
│   ├── tools.py          # FAO-56 / FAO-33 agronomic & weather tools
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── index.html        # WhatsApp RTL UI + Judge Trace panel
│   ├── style.css
│   └── app.js
├── .gitignore
└── render.yaml
```

## Local Setup

1. **Install dependencies**:
   ```bash
   cd backend
   pip install -r requirements.txt
   ```

2. **Configure environment variables**:
   Copy `backend/.env.example` to `backend/.env` and add your Gemini API key(s):
   ```env
   GEMINI_API_KEY_1=your_primary_gemini_api_key
   GEMINI_API_KEY_2=your_backup_gemini_api_key
   ```

3. **Run the server**:
   ```bash
   cd backend
   uvicorn main:app --host 127.0.0.1 --port 8000 --reload
   ```

4. **Open in browser**:
   Visit `http://127.0.0.1:8000/app/`
