 # SkillMirror – AI-Powered Skill Assessment & Interview Preparation Platform

## 🚀 About the Project

SkillMirror is an AI-powered web application designed to help students evaluate their technical skills, identify areas for improvement, and prepare for job interviews.

It provides personalized feedback, tracks learning progress, and helps students build confidence for placement opportunities.

## 🎯 Problem Statement

Many students struggle to understand their actual skill levels and identify the areas they need to improve before attending placement interviews.

SkillMirror addresses this challenge by providing a centralized platform for skill assessment, personalized feedback, progress tracking, and interview preparation.

## ✨ Key Features

- **User Authentication:** Secure registration and login.
- **Skill Assessment:** Evaluate skills through interactive assessments.
- **AI-Powered Feedback:** Receive personalized feedback and improvement suggestions.
- **Progress Tracking:** Monitor learning progress over time.
- **Interview Preparation:** Practice interview questions and improve confidence.
- **Performance Reports:** Review assessment results and performance.
- **Password Recovery:** Reset forgotten passwords through email.

## 🛠️ Technologies Used

- **Backend:** Python, Flask
- **Frontend:** HTML, CSS, JavaScript
- **Database:** SQLite
- **AI Integration:** Sarvam AI
- **Email Service:** SMTP
- **Development Tools:** Antigravity, Git, GitHub

## 📂 Project Structure

```text
SkillMirror/
├── app.py
├── auth.py
├── config.py
├── db.py
├── interview.py
├── comparison.py
├── achievements.py
├── pdf_report.py
├── requirements.txt
├── .env.example
├── DEPLOYMENT.md
├── database/
├── migrations/
├── scripts/
├── static/
│   ├── css/
│   ├── js/
│   └── audio/
├── templates/
└── wsgi.py
```

## ⚙️ Installation and Setup

### 1. Clone the repository

```bash
git clone https://github.com/YOUR-USERNAME/SkillMirror.git
cd SkillMirror
```

### 2. Create a virtual environment

```bash
python -m venv venv
```

### 3. Activate the environment

**Windows:**

```powershell
.\venv\Scripts\Activate.ps1
```

### 4. Install dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure environment variables

Copy `.env.example` to `.env` and add your own configuration values and API credentials.

Never upload your actual `.env` file or secret keys to GitHub.

### 6. Run the application

```bash
python app.py
```

Open your browser and visit:

`http://127.0.0.1:5000`

## 🔮 Future Enhancements

- Advanced AI-based skill gap analysis.
- Personalized learning roadmaps.
- More realistic mock interview simulations.
- Enhanced analytics and performance insights.
- Cloud deployment and scalability improvements.

## 👩‍💻 Developer

**Developed as a B.Tech Computer Science and Engineering project.**

---

⭐ If you find this project interesting, consider giving the repository a star!