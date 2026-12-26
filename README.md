<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:022c22,55:065f46,100:10b981&height=200&section=header&text=%F0%9F%9B%A1%EF%B8%8F%20SafePay&fontSize=48&fontColor=ffffff&animation=fadeIn&fontAlignY=38&desc=Real-Time%20Credit%20Card%20Fraud%20Detection&descAlignY=58&descSize=17" width="100%" alt="SafePay — Real-Time Credit Card Fraud Detection" />

**A production-grade, auditable, and explainable fraud detection system**<br/>
Real-time ML inference · SHAP explainability · Professional analytics dashboard

<br/>

<a href="https://github.com/amlakbekaluachule/SafePay/stargazers"><img src="https://img.shields.io/github/stars/amlakbekaluachule/SafePay?style=for-the-badge&color=10b981&logo=github&logoColor=white&label=Stars" alt="GitHub stars" /></a>
<a href="https://github.com/amlakbekaluachule/SafePay/network/members"><img src="https://img.shields.io/github/forks/amlakbekaluachule/SafePay?style=for-the-badge&color=065f46&logo=github&logoColor=white&label=Forks" alt="GitHub forks" /></a>
<a href="https://github.com/amlakbekaluachule/SafePay/issues"><img src="https://img.shields.io/github/issues/amlakbekaluachule/SafePay?style=for-the-badge&color=022c22&logo=github&logoColor=white&label=Issues" alt="GitHub issues" /></a>

<br/><br/>

<img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
<img src="https://img.shields.io/badge/React-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React" />
<img src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript" />
<img src="https://img.shields.io/badge/PostgreSQL-316192?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL" />
<img src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker" />
<img src="https://img.shields.io/badge/scikit--learn-F7931E?style=flat-square&logo=scikitlearn&logoColor=white" alt="scikit-learn" />

</div>

---

## 🎮 Live Demo

### **[▶ Try the interactive demo](https://amlakbekaluachule.github.io/SafePay/)**

[![Live Demo](https://img.shields.io/badge/Live_Demo-GitHub_Pages-10b981?style=for-the-badge&logo=github&logoColor=white)](https://amlakbekaluachule.github.io/SafePay/)

A seeded transaction-stream simulator with attack-pattern injection (velocity bursts, impossible travel, amount anomalies, merchant mismatch, card testing), real-time scoring that mirrors the backend's feature engineering and rule scorer weight-for-weight, an explainability waterfall per transaction, a fraud-weather map, and a threshold laboratory with live precision/recall on labeled data. Simulated data, clearly labeled — and it can score through a real deployed API if you connect one. Deploy/scaling guide: [docs/SCALING.md](docs/SCALING.md).

---

## ⚡ Why SafePay

Fraud decisions happen in milliseconds — and every decision has to be explainable after the fact. SafePay pairs **sub-100ms real-time inference** with **SHAP-based explainability** and a **full audit trail**, so a flagged transaction is never a black box.

| | Feature | What it does |
|---|---|---|
| 🚨 | **Real-time detection** | Scores transactions as they arrive, with sub-100ms latency |
| 🔍 | **Explainability** | SHAP values show exactly which features drove each decision |
| 📊 | **Analytics dashboard** | React/TypeScript monitoring for fraud patterns and model behavior |
| 🧾 | **Audit logging** | Every prediction recorded in PostgreSQL for review and compliance |
| 🧠 | **ML pipeline** | Feature engineering, imbalance handling, and model training |
| 🐳 | **Docker deployment** | One command brings up the full stack |

---

## 🏗️ Architecture

```mermaid
flowchart LR
    A[💳 Transaction] --> B[Data Pipeline<br/>ingestion + features]
    B --> C[FastAPI ML API<br/>real-time inference]
    C --> D{ Fraud<br/>score }
    D -->|flag| E[🚨 Alert + audit log]
    D -->|clear| F[✅ Approved]
    C --> G[(PostgreSQL<br/>transactions · predictions · audit)]
    G --> H[📊 React Dashboard<br/>analytics + SHAP explanations]
    I[Training Pipeline<br/>feature engineering + SHAP] -.-> C
```

- **ML API** — FastAPI service for real-time fraud detection with model explainability
- **Analytics Dashboard** — React/TypeScript interface for monitoring and analytics
- **ML Pipeline** — Training pipeline with feature engineering and SHAP-based explainability
- **Data Pipeline** — Real-time transaction ingestion and feature computation, with a feature store for efficient inference
- **Database** — PostgreSQL for transactions, predictions, and audit logs

Deeper dives: [ARCHITECTURE.md](ARCHITECTURE.md) · [DEPLOYMENT.md](DEPLOYMENT.md) · [QUICKSTART.md](QUICKSTART.md)

---

## 🚀 Quick Start

```bash
git clone https://github.com/amlakbekaluachule/SafePay.git
cd SafePay

# Start all services
docker compose up --build

# In another terminal, train the model
docker compose exec backend python training/train_model.py
docker compose restart backend
```

Then open:

- **Dashboard** — http://localhost:3000
- **API docs** — http://localhost:8000/docs
- **API** — http://localhost:8000/api/v1

Full local-development setup is in [QUICKSTART.md](QUICKSTART.md).

---

## 📁 Project Structure

```
SafePay/
├── backend/              # ML API and training pipeline
│   ├── app/
│   │   ├── api/         # API endpoints
│   │   ├── models/      # Database models
│   │   ├── ml/          # ML models and inference
│   │   ├── services/    # Business logic
│   │   └── main.py      # FastAPI app
│   ├── training/        # Model training scripts
│   ├── alembic/         # Database migrations
│   └── requirements.txt
├── frontend/            # React dashboard
│   ├── src/
│   │   ├── components/  # React components
│   │   ├── services/    # API clients
│   │   └── App.tsx
│   └── package.json
├── docker-compose.yml
├── ARCHITECTURE.md
├── DEPLOYMENT.md
└── QUICKSTART.md
```

---

<div align="center">

Built by [**Amlakbekalu Achule**](https://github.com/amlakbekaluachule) · Columbia University

<sub>If SafePay helps you or sparks an idea, a ⭐ helps other builders find it.</sub>

</div>
