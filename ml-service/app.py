"""
AI Resume Analyzer — Python ML Microservice (Updated)
======================================================
CHANGES FROM ORIGINAL:
  - Loads trained Random Forest model on startup (if available)
  - RF prediction runs alongside TF-IDF cosine similarity
  - RF confidence score is used to boost/adjust the final match score
  - Returns rf_confidence and rf_relevant in API response
  - New /train-status endpoint to check model state
  - Preprocessing now expands skill abbreviations (ML→machine learning, etc.)

TECHNIQUES:
  - spaCy          → NER to extract skills and entities
  - TF-IDF         → Text vectorization
  - Cosine Similarity → Base match score
  - Random Forest  → Relevance classification + score boost
  - OpenAI GPT     → Human feedback and suggestions (optional)

HOW TO RUN:
  pip install -r requirements.txt
  python -m spacy download en_core_web_sm
  python app.py

TO TRAIN THE MODEL FIRST:
  python train_model.py --synthetic --samples 2000
  (or: python train_model.py --dataset your_data.csv)
"""

import os
import re
import json
from flask import Flask, request, jsonify
from flask_cors import CORS
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import spacy

# ── Load optional dependencies ────────────────────────────────
try:
    from openai import OpenAI
    openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY", ""))
    USE_OPENAI = bool(os.getenv("OPENAI_API_KEY"))
except ImportError:
    USE_OPENAI = False

try:
    nlp = spacy.load("en_core_web_sm")
    SPACY_LOADED = True
except OSError:
    print("⚠️  spaCy model not found. Run: python -m spacy download en_core_web_sm")
    SPACY_LOADED = False

# ── Load trained Random Forest model (if available) ──────────
try:
    from train_model import load_models, predict_relevance, preprocess_text
    RF_VECTORIZER, RF_MODEL = load_models()
    RF_LOADED = RF_VECTORIZER is not None and RF_MODEL is not None
    if RF_LOADED:
        print("✅ Random Forest model loaded from models/")
    else:
        print("ℹ️  No trained RF model found. Run: python train_model.py --synthetic")
        print("   Falling back to TF-IDF cosine similarity only.")
except ImportError:
    RF_LOADED = False
    print("ℹ️  train_model.py not found. RF scoring disabled.")

    def preprocess_text(text):
        """Fallback preprocessing without train_model module."""
        if not text:
            return ""
        synonyms = {
            r"\bml\b": "machine learning",
            r"\bnlp\b": "natural language processing",
            r"\bai\b": "artificial intelligence",
            r"\bjs\b": "javascript",
            r"\bts\b": "typescript",
        }
        text = text.lower()
        for pattern, replacement in synonyms.items():
            text = re.sub(pattern, replacement, text)
        text = re.sub(r'[^a-z0-9\s]', ' ', text)
        return re.sub(r'\s+', ' ', text).strip()

app = Flask(__name__)
CORS(app)


# ── Tech Skills Dictionary ────────────────────────────────────
TECH_SKILLS = {
    "python", "java", "javascript", "typescript", "c++", "c#", "ruby", "go", "rust",
    "php", "swift", "kotlin", "scala", "r", "matlab",
    "spring", "spring boot", "react", "angular", "vue", "django", "flask",
    "node.js", "express", "fastapi", "hibernate", "junit",
    "mysql", "postgresql", "mongodb", "redis", "oracle", "sqlite", "cassandra",
    "elasticsearch", "dynamodb", "firebase",
    "aws", "azure", "gcp", "docker", "kubernetes", "jenkins", "terraform",
    "ci/cd", "github actions", "ansible",
    "git", "github", "linux", "rest", "graphql", "microservices", "agile",
    "scrum", "jira", "machine learning", "deep learning", "tensorflow",
    "pytorch", "scikit-learn", "pandas", "numpy", "spark", "natural language processing",
    "artificial intelligence", "random forest", "nlp", "computer vision",
}



# ═══════════════════════════════════════════════════════════════
#  MULTI-DIMENSIONAL SCORING ENGINE
#  Four sub-scores returned alongside the existing matchScore.
#  matchScore (TF-IDF + RF) is preserved unchanged.
#
#  skillScore        — how many JD-required skills appear in resume
#  experienceScore   — evidence of relevant work history
#  projectScore      — presence and quality of project work
#  resumeQualityScore — ATS-friendliness and resume structure
# ═══════════════════════════════════════════════════════════════

def calculate_skill_score(matched: set, jd_keywords: set) -> float:
    """
    Ratio of JD-required skills found in the resume.
    matched  = resume_keywords ∩ jd_keywords (already computed in analyze())
    Returns 0-100.
    """
    total_jd = len(jd_keywords)
    if total_jd == 0:
        return 50.0
    raw = (len(matched) / total_jd) * 100
    return round(min(100.0, raw), 1)


def calculate_experience_score(resume_text: str, job_description: str) -> float:
    """
    Heuristic score for work-experience relevance.
    Checks: experience section presence, date patterns (real work history),
    experience-level alignment, role-title overlap.
    Returns 0-100.
    """
    resume_lower    = resume_text.lower()
    jd_lower        = job_description.lower()
    score           = 30.0   # base — everyone starts at 30

    # ── Section presence ────────────────────────────────────
    exp_section_markers = [
        'experience', 'work history', 'employment', 'career',
        'worked at', 'working at', 'professional background',
    ]
    if any(m in resume_lower for m in exp_section_markers):
        score += 20.0

    # ── Date patterns → evidence of real history ────────────
    year_patterns = re.findall(r'\b(20\d{2}|19\d{2})\b', resume_text)
    if len(year_patterns) >= 4:
        score += 20.0
    elif len(year_patterns) >= 2:
        score += 12.0
    elif len(year_patterns) >= 1:
        score += 6.0

    # ── JD experience level vs resume signals ───────────────
    jd_wants_senior = any(k in jd_lower for k in [
        'senior', '5+ years', '5 years', '7 years', 'lead ', 'principal', 'staff',
    ])
    jd_wants_mid = any(k in jd_lower for k in [
        '3 years', '4 years', '3-5 years', 'mid-level', 'mid level',
    ])
    jd_wants_junior = any(k in jd_lower for k in [
        'junior', 'entry level', 'entry-level', '0-2 years', '1 year', '2 years',
        'fresher', 'graduate', 'intern',
    ])

    if jd_wants_senior and len(year_patterns) >= 4:
        score += 15.0
    elif jd_wants_mid and len(year_patterns) >= 2:
        score += 12.0
    elif jd_wants_junior and any(k in resume_lower for k in [
        'intern', 'project', 'fresher', 'graduate',
    ]):
        score += 15.0

    # ── Role title overlap ──────────────────────────────────
    common_titles = [
        'developer', 'engineer', 'analyst', 'manager', 'architect',
        'designer', 'consultant', 'specialist', 'scientist', 'lead',
    ]
    for title in common_titles:
        if title in jd_lower and title in resume_lower:
            score += 5.0
            break   # only one bonus

    return round(min(100.0, score), 1)


def calculate_project_score(resume_text: str, job_description: str) -> float:
    """
    Heuristic score for project relevance and depth.
    Checks: projects section, action verbs, impact language,
    tech-stack overlap, open-source / internship contributions.
    Returns 0-100.
    """
    resume_lower = resume_text.lower()
    jd_lower     = job_description.lower()
    score        = 20.0   # base

    # ── Project section markers + action verbs ──────────────
    project_verbs = [
        'project', 'built', 'developed', 'created', 'implemented',
        'designed', 'deployed', 'architected', 'engineered', 'launched',
    ]
    verb_hits = sum(1 for v in project_verbs if v in resume_lower)
    if verb_hits >= 5:
        score += 25.0
    elif verb_hits >= 3:
        score += 18.0
    elif verb_hits >= 1:
        score += 10.0

    # ── Impact / measurable language ────────────────────────
    impact_signals = [
        'improved', 'increased', 'reduced', 'optimized', 'automated',
        'delivered', 'scaled', 'saved', 'performance', 'users', 'revenue',
    ]
    has_metric   = bool(re.search(r'\d+\s*%|\d{3,}\s*users|\$\d', resume_text))
    impact_hits  = sum(1 for w in impact_signals if w in resume_lower)

    if has_metric:
        score += 15.0
    if impact_hits >= 4:
        score += 15.0
    elif impact_hits >= 2:
        score += 8.0

    # ── Tech-stack overlap ───────────────────────────────────
    jd_tech     = {s for s in TECH_SKILLS if s in jd_lower}
    resume_tech = {s for s in TECH_SKILLS if s in resume_lower}
    overlap     = len(jd_tech & resume_tech)
    if overlap >= 6:
        score += 15.0
    elif overlap >= 3:
        score += 10.0
    elif overlap >= 1:
        score += 5.0

    # ── Open-source / internship / GitHub bonus ─────────────
    if any(k in resume_lower for k in [
        'internship', 'intern', 'github', 'open source',
        'open-source', 'contribution', 'hackathon',
    ]):
        score += 10.0

    return round(min(100.0, score), 1)


def calculate_resume_quality_score(resume_text: str) -> float:
    """
    ATS-friendliness and structural quality of the resume.
    Checks: key sections present, length, action verbs,
    measurable achievements; penalises keyword stuffing.
    Returns 0-100.
    """
    resume_lower = resume_text.lower()
    word_count   = len(resume_text.split())
    score        = 10.0   # base

    # ── Key section checklist ────────────────────────────────
    section_map = {
        'contact':    ['email', 'phone', 'linkedin', '@'],
        'summary':    ['summary', 'objective', 'profile', 'about'],
        'experience': ['experience', 'employment', 'work history'],
        'education':  ['education', 'degree', 'university', 'college', 'bachelor', 'master'],
        'skills':     ['skills', 'technologies', 'technical skills', 'tools'],
        'projects':   ['project', 'built', 'developed', 'created'],
    }
    found = sum(
        1 for markers in section_map.values()
        if any(m in resume_lower for m in markers)
    )
    score += (found / len(section_map)) * 30.0

    # ── Length check (optimal: 200–800 words) ───────────────
    if 200 <= word_count <= 800:
        score += 22.0
    elif 100 <= word_count <= 1200:
        score += 14.0
    elif word_count > 0:
        score += 5.0

    # ── Action verb density ──────────────────────────────────
    action_verbs = [
        'led', 'built', 'designed', 'developed', 'implemented',
        'managed', 'created', 'improved', 'optimized', 'delivered',
        'architected', 'analyzed', 'deployed', 'collaborated',
        'mentored', 'automated', 'streamlined', 'launched',
    ]
    verb_count = sum(1 for v in action_verbs if v in resume_lower)
    if verb_count >= 6:
        score += 20.0
    elif verb_count >= 3:
        score += 12.0
    elif verb_count >= 1:
        score += 5.0

    # ── Quantified achievements ──────────────────────────────
    metrics = re.findall(r'\b\d+[%+]|\b\d{3,}\b', resume_text)
    if len(metrics) >= 4:
        score += 12.0
    elif len(metrics) >= 1:
        score += 6.0

    # ── Penalty: keyword stuffing ────────────────────────────
    skills_idx = resume_lower.find('skills')
    if skills_idx != -1:
        skills_snippet = resume_lower[skills_idx: skills_idx + 600]
        if skills_snippet.count(',') > 30:
            score -= 10.0

    return round(min(100.0, max(0.0, score)), 1)

# ═══════════════════════════════════════════════════════════════
#  MAIN ANALYSIS ENDPOINT
# ═══════════════════════════════════════════════════════════════

@app.route("/analyze", methods=["POST"])
def analyze():
    """
    Analyze a resume against a job description.

    Request JSON:
    {
        "resume_text": "...",
        "job_description": "..."
    }

    Response JSON:
    {
        "matchScore":             78.5,    combined TF-IDF + RF score
        "keywordsMatched":        "Java,Spring,REST",
        "missingKeywords":        "Docker,AWS",
        "feedbackPoints":         "- Strong backend...",
        "improvementSuggestions": "1. Add cloud experience...",
        "summary":                "Experienced Java developer...",
        "rfConfidence":           0.82,   RF relevance confidence (0-1)
        "rfRelevant":             true,   RF classification result
        "scoringMethod":          "RF+TF-IDF" or "TF-IDF"
    }
    """
    try:
        data = request.get_json()
        resume_text     = data.get("resume_text", "")
        job_description = data.get("job_description", "")

        if not resume_text or not job_description:
            return jsonify({"error": "resume_text and job_description are required"}), 400

        # ── Step 1: TF-IDF Cosine Similarity (base score) ────
        base_score = calculate_match_score(resume_text, job_description)

        # ── Step 2: Random Forest boost (if model available) ─
        rf_result = {}
        final_score = base_score

        if RF_LOADED:
            rf_result = predict_relevance(
                resume_text, job_description,
                RF_VECTORIZER, RF_MODEL
            )
            # Apply RF boost to base score (clamped 0-100)
            final_score = min(100.0, max(0.0, base_score + rf_result.get("rf_score_boost", 0)))
            scoring_method = "RF+TF-IDF"
        else:
            rf_result = {"rf_relevant": True, "rf_confidence": 0.5, "rf_score_boost": 0.0}
            scoring_method = "TF-IDF"

        # ── Step 3: Keyword extraction ───────────────────────
        resume_keywords = extract_keywords(resume_text)
        jd_keywords     = extract_keywords(job_description)
        matched = resume_keywords.intersection(jd_keywords)
        missing = jd_keywords - resume_keywords

        # ── Step 4: Generate feedback ────────────────────────
        feedback, suggestions = generate_feedback(
            resume_text, job_description, final_score, matched, missing
        )

        # ── Step 5: Generate summary ─────────────────────────
        summary = generate_summary(resume_text)

        # ── Step 6: Multi-dimensional sub-scores ─────────────
        skill_score   = calculate_skill_score(matched, jd_keywords)
        exp_score     = calculate_experience_score(resume_text, job_description)
        proj_score    = calculate_project_score(resume_text, job_description)
        quality_score = calculate_resume_quality_score(resume_text)

        # ── Step 7: Weighted composite score ──────────────────
        #
        # matchScore is now a TRUE composite, not just TF-IDF.
        #
        # Default weights (must sum to 100):
        #   Keyword / Skill match  : 40%  — does the resume contain the right skills?
        #   Experience relevance   : 25%  — does work history support the role?
        #   Project depth          : 25%  — is there practical evidence of those skills?
        #   Resume quality         : 10%  — is the resume well-structured and ATS-friendly?
        #
        # The raw TF-IDF + RF score (final_score) is used ONLY as the
        # keyword component, replacing the stand-alone skill_score for
        # this weight because it carries semantic signal from TF-IDF.
        #
        W_KEYWORD    = 0.40
        W_EXPERIENCE = 0.25
        W_PROJECT    = 0.25
        W_QUALITY    = 0.10

        composite_score = (
                final_score   * W_KEYWORD    +   # TF-IDF + RF keyword signal (0-100)
                exp_score     * W_EXPERIENCE +   # experience heuristic (0-100)
                proj_score    * W_PROJECT    +   # project depth heuristic (0-100)
                quality_score * W_QUALITY        # resume quality heuristic (0-100)
        )
        composite_score = round(min(100.0, max(0.0, composite_score)), 1)

        # Update feedback to use composite score for accurate messaging
        feedback, suggestions = generate_feedback(
            resume_text, job_description, composite_score, matched, missing
        )
        # Re-generate summary with the updated context
        summary = generate_summary(resume_text)

        return jsonify({
            # ── Primary score: weighted composite (keyword + exp + project + quality)
            "matchScore":             composite_score,

            # ── Raw keyword-only score (TF-IDF + RF) — kept for transparency
            "keywordScore":           round(final_score, 1),

            # ── Keyword analysis
            "keywordsMatched":        ", ".join(sorted(matched)),
            "missingKeywords":        ", ".join(sorted(missing)),

            # ── Text output
            "feedbackPoints":         feedback,
            "improvementSuggestions": suggestions,
            "summary":                summary,

            # ── ML metadata
            "rfConfidence":           rf_result.get("rf_confidence", 0.5),
            "rfRelevant":             rf_result.get("rf_relevant", True),
            "rfScoreBoost":           rf_result.get("rf_score_boost", 0.0),
            "scoringMethod":          "Composite(Keyword+Experience+Project+Quality)" if not RF_LOADED else "Composite(RF+TF-IDF+Experience+Project+Quality)",

            # ── Sub-scores (for breakdown display)
            "skillScore":         skill_score,
            "experienceScore":    exp_score,
            "projectScore":       proj_score,
            "resumeQualityScore": quality_score,

            # ── Weights used (so frontend can show the formula)
            "weights": {
                "keyword":    int(W_KEYWORD    * 100),
                "experience": int(W_EXPERIENCE * 100),
                "project":    int(W_PROJECT    * 100),
                "quality":    int(W_QUALITY    * 100),
            },
        })

    except Exception as e:
        print(f"Error in /analyze: {e}")
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════
#  GENERATE IMPROVED RESUME ENDPOINT (from previous implementation)
# ═══════════════════════════════════════════════════════════════

@app.route("/generate-improved-resume", methods=["POST"])
def generate_improved_resume():
    """
    Generate structured improved resume data.
    (Full implementation is in the previous version of app.py — preserved here)
    """
    try:
        data = request.get_json()
        resume_text      = data.get("resume_text", "")
        job_description  = data.get("job_description", "")
        missing_keywords = data.get("missing_keywords", "")
        suggestions      = data.get("suggestions", "")

        if not resume_text:
            return jsonify({"error": "resume_text is required"}), 400

        if USE_OPENAI:
            result = _generate_improved_resume_gpt(resume_text, job_description, missing_keywords, suggestions)
        else:
            result = _generate_improved_resume_rule_based(resume_text, job_description, missing_keywords, suggestions)

        return jsonify(result)
    except Exception as e:
        print(f"Error in /generate-improved-resume: {e}")
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════
#  TRAIN STATUS ENDPOINT
#  Lets the Java backend (and admin UI) check if RF model is loaded
# ═══════════════════════════════════════════════════════════════

@app.route("/train-status", methods=["GET"])
def train_status():
    """Check training status and model metadata."""
    from pathlib import Path
    meta_path = Path(__file__).parent / "models" / "model_meta.json"
    meta = {}
    if meta_path.exists():
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except Exception:
            pass

    return jsonify({
        "rf_model_loaded":   RF_LOADED,
        "spacy_loaded":      SPACY_LOADED,
        "openai_enabled":    USE_OPENAI,
        "scoring_method":    "RF+TF-IDF" if RF_LOADED else "TF-IDF",
        "model_meta":        meta,
    })


# ═══════════════════════════════════════════════════════════════
#  HEALTH CHECK
# ═══════════════════════════════════════════════════════════════

@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status":          "running",
        "spacy_loaded":    SPACY_LOADED,
        "openai_enabled":  USE_OPENAI,
        "rf_loaded":       RF_LOADED,
        "scoring_method":  "RF+TF-IDF" if RF_LOADED else "TF-IDF",
        "message":         "AI Resume Analyzer ML Service is running!",
        "endpoints": [
            "POST /analyze",
            "POST /generate-improved-resume",
            "GET  /train-status",
            "GET  /health",
        ]
    })


# ═══════════════════════════════════════════════════════════════
#  CORE ML FUNCTIONS
# ═══════════════════════════════════════════════════════════════

def calculate_match_score(resume_text: str, job_description: str) -> float:
    """TF-IDF cosine similarity. Preprocesses text before scoring."""
    try:
        # Use consistent preprocessing (expands abbreviations)
        clean_resume = preprocess_text(resume_text)
        clean_jd     = preprocess_text(job_description)

        vectorizer = TfidfVectorizer(
            stop_words="english",
            ngram_range=(1, 2),
            max_features=1000,
        )
        tfidf_matrix  = vectorizer.fit_transform([clean_resume, clean_jd])
        similarity    = cosine_similarity(tfidf_matrix[0], tfidf_matrix[1])[0][0]
        score         = min(100.0, similarity * 200)
        return round(score, 2)

    except Exception as e:
        print(f"TF-IDF error: {e}")
        return 50.0


# ── Noise words that must NEVER appear as "missing skills" ─────────────────
# These are JD structural words, generic verbs, adjectives, and filler phrases
# that the old capitalized-word regex was incorrectly treating as skills.
KEYWORD_NOISE = {
    # JD section headers & meta-words
    "responsibilities", "qualifications", "requirements", "required", "preferred",
    "skills", "tools", "technologies", "experience", "knowledge", "understanding",
    "familiarity", "proficiency", "ability", "background", "expertise",
    "education", "degree", "bachelor", "master", "internship", "entry",
    "level", "junior", "senior", "full", "type", "key", "good", "basic",
    "strong", "preferred", "tools & technologies", "job", "role",
    # Generic action verbs (appear in JD bullets, not actual skills)
    "analyze", "develop", "maintain", "gather", "write", "build", "work",
    "create", "support", "manage", "design", "implement", "collaborate",
    "communicate", "present", "understand", "learn", "use", "apply",
    "identify", "ensure", "provide", "prepare", "assist", "perform",
    # Common adjectives / descriptors
    "critical", "statistical", "technical", "analytical", "excellent",
    "effective", "efficient", "relevant", "various", "multiple",
    # Single letters and common words that slip through
    "go", "r", "c", "a", "an", "the", "in", "for", "with", "and", "or",
    "to", "of", "is", "be", "as", "at", "by", "on", "it", "if",
    # Microsoft Office / Google non-specific terms
    "sheets", "excel", "google", "microsoft",
    # Generic tool category names (too broad to be useful)
    "tools & technologies excel / google sheets",
}

# ── Skills that need EXACT / meaningful context to count ────────────────────
# These words exist in TECH_SKILLS but are so generic that a JD mentioning
# them as concepts (not as tools) shouldn't count them as required skills.
CONTEXT_REQUIRED_SKILLS = {
    "statistics", "data science", "computer science",
}


def extract_keywords(text: str) -> set:
    """
    Extract ONLY genuine technical skills and tools from text.

    Strategy:
    1. TECH_SKILLS dictionary — exact multi-word skill matching (highest quality)
    2. spaCy NER — PRODUCT entities only (catches tool names like TensorFlow,
       Power BI, Tableau that aren't in the dictionary)
    3. Known tech abbreviations — hand-curated short-form tech terms
    The old "any capitalized word" fallback is REMOVED — it was the main
    source of noise (section headers, verbs, adjectives all start sentences).
    """
    keywords = set()
    text_lower = text.lower()

    # ── 1. TECH_SKILLS dictionary (most reliable) ──────────────
    for skill in TECH_SKILLS:
        # For context-sensitive skills, require them near tech keywords
        if skill in CONTEXT_REQUIRED_SKILLS:
            # Only count if surrounded by other tech context
            skill_idx = text_lower.find(skill)
            if skill_idx != -1:
                context = text_lower[max(0, skill_idx-80):skill_idx+80]
                tech_context = ["algorithm", "model", "analysis", "python",
                                "machine", "learning", "data", "engineer",
                                "analyst", "programming", "library", "framework"]
                if any(tc in context for tc in tech_context):
                    keywords.add(skill)
        else:
            if skill in text_lower:
                keywords.add(skill)

    # ── 2. spaCy PRODUCT entities only (tool/software names) ───
    # Use PRODUCT only — not ORG (catches company names) or GPE (cities)
    if SPACY_LOADED:
        doc = nlp(text[:50000])
        for ent in doc.ents:
            if ent.label_ == "PRODUCT":
                word = ent.text.lower().strip()
                # Must be 2+ chars, not in noise list, not a stopword
                if (len(word) >= 2
                        and word not in KEYWORD_NOISE
                        and not word.isdigit()
                        and word in TECH_SKILLS):
                    keywords.add(word)

    # ── 3. Known tech abbreviations (short forms regex misses) ──
    TECH_ABBREVIATIONS = {
        "ml", "ai", "nlp", "cv", "dl", "sql", "api", "sdk", "ide",
        "oop", "mvc", "orm", "jwt", "aws", "gcp", "css", "html",
        "vcs", "etl", "bi", "rpa", "eda", "llm",
    }
    words_in_text = set(re.findall(r'\b[a-z0-9+#./]{2,}\b', text_lower))
    for abbr in TECH_ABBREVIATIONS:
        if abbr in words_in_text:
            keywords.add(abbr)

    # ── 4. Remove noise words from final set ────────────────────
    keywords -= KEYWORD_NOISE
    # Also remove any single-character tokens and pure numbers
    keywords = {k for k in keywords if len(k) >= 2 and not k.isdigit()}

    return keywords


def generate_feedback(resume_text, job_description, score, matched, missing):
    if USE_OPENAI:
        return _gpt_feedback(resume_text, job_description, score, matched, missing)
    return _rule_based_feedback(score, matched, missing)


def _gpt_feedback(resume_text, job_description, score, matched, missing):
    try:
        prompt = f"""You are an expert resume reviewer.
Match Score: {score}%
Matched Skills: {', '.join(list(matched)[:10])}
Missing Skills: {', '.join(list(missing)[:10])}
Resume (2000 chars): {resume_text[:2000]}
Job Description (1000 chars): {job_description[:1000]}

Respond in this EXACT JSON format:
{{"feedback": "- Point 1\\n- Point 2\\n- Point 3", "suggestions": "1. Suggestion 1\\n2. Suggestion 2"}}"""

        response = openai_client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=600, temperature=0.7,
        )
        result = json.loads(response.choices[0].message.content)
        return result.get("feedback", ""), result.get("suggestions", "")
    except Exception as e:
        print(f"GPT error: {e}")
        return _rule_based_feedback(score, matched, missing)


def _rule_based_feedback(score, matched, missing):
    feedback_points = []
    suggestions = []

    if score >= 80:
        feedback_points.extend([
            "✅ Excellent match! Your resume aligns very well with the job requirements",
            "✅ Strong keyword coverage — most required skills are present",
        ])
    elif score >= 60:
        feedback_points.extend([
            "⚡ Good match with the job description — you meet most requirements",
            "⚡ Several important keywords are present in your resume",
        ])
    elif score >= 40:
        feedback_points.extend([
            "⚠️ Fair match — your resume partially aligns with the requirements",
            "⚠️ There are significant gaps in the required skills coverage",
        ])
    else:
        feedback_points.extend([
            "❌ Low match — your resume needs significant improvements for this role",
            "❌ Many required keywords and skills are missing from your resume",
        ])

    if matched:
        feedback_points.append(f"✅ Strong skills detected: {', '.join(list(matched)[:5])}")
    if missing:
        feedback_points.append(f"⚠️ Missing important keywords: {', '.join(list(missing)[:5])}")
    feedback_points.append("💡 Tailor your resume specifically to each job description for better results")

    if missing:
        suggestions.append(f"1. Add missing skills to your resume: {', '.join(list(missing)[:3])}")
    else:
        suggestions.append("1. Your skill coverage is strong — quantify your achievements more")

    suggestions.extend([
        "2. Add measurable achievements (e.g., 'Improved performance by 40%')",
        "3. Use bullet points starting with strong action verbs (Led, Built, Designed, Optimized)",
        "4. Add a professional summary at the top targeting this specific role",
        "5. Ensure your contact information and LinkedIn profile are up to date",
    ])

    return "\n".join(feedback_points), "\n".join(suggestions)


def generate_summary(resume_text: str) -> str:
    """
    Generate a structured, informative professional summary without requiring OpenAI.

    Extracts real signals from the resume text:
      - Candidate name (first meaningful line)
      - Likely role target (from job titles / objective lines)
      - Years of experience (from date patterns)
      - Top skills (up to 5)
      - Education level
      - Project count
      - Internship / open-source signals

    Composes a paragraph a recruiter can actually use.
    """
    if USE_OPENAI:
        try:
            prompt = (
                "You are an expert technical recruiter. Read this resume and write a "
                "structured 3-4 sentence professional summary that covers: "
                "(1) the candidate's role and experience level, "
                "(2) their top 3-5 technical skills, "
                "(3) notable projects or achievements, "
                "(4) education background. "
                "Be specific — use actual details from the resume, not generic phrases.\n\n"
                f"Resume:\n{resume_text[:3000]}"
            )
            response = openai_client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=[{"role": "user", "content": prompt}],
                max_tokens=250,
                temperature=0.4,
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            print(f"GPT summary error: {e}")

    # ── Rule-based structured summary (no OpenAI needed) ─────────
    resume_lower = resume_text.lower()
    lines        = [l.strip() for l in resume_text.split("\n") if l.strip()]

    # 1. Candidate name — first short line that isn't an email/URL
    name = "The candidate"
    for line in lines[:6]:
        if (3 <= len(line.split()) <= 5
                and "@" not in line
                and "http" not in line.lower()
                and not re.search(r"\d{5,}", line)):
            name = line.strip()
            break

    # 2. Role target — look for objective, summary, or common title patterns
    role = ""
    role_patterns = [
        r"(?:objective|summary|profile)[:\s]+([^\n]{10,80})",
        r"(?:seeking|aspiring|experienced|skilled)[\s]+([^\n]{10,60})",
    ]
    for pat in role_patterns:
        m = re.search(pat, resume_lower)
        if m:
            role = m.group(1).strip().capitalize()
            break

    # If no explicit objective, infer from JD-style title words in the resume
    if not role:
        title_words = [
            "software engineer", "data scientist", "frontend developer",
            "backend developer", "full stack developer", "data analyst",
            "machine learning engineer", "devops engineer", "product manager",
            "android developer", "ios developer", "cloud engineer",
            "java developer", "python developer", "web developer",
        ]
        for tw in title_words:
            if tw in resume_lower:
                role = tw.title()
                break

    # 3. Years of experience from date ranges
    years = re.findall(r"\b(20\d{2}|19\d{2})\b", resume_text)
    exp_years = 0
    if len(years) >= 2:
        try:
            exp_years = max(int(y) for y in years) - min(int(y) for y in years)
        except ValueError:
            pass

    # 4. Top skills (up to 5 most specific)
    skills_found = sorted(
        [s for s in TECH_SKILLS if s in resume_lower],
        key=lambda s: -len(s)          # prefer multi-word skills first
    )[:5]

    # 5. Education level
    edu_level = ""
    if any(k in resume_lower for k in ["ph.d", "phd", "doctorate"]):
        edu_level = "PhD"
    elif any(k in resume_lower for k in ["master", "m.tech", "m.e.", "mba", "m.sc"]):
        edu_level = "Master's degree"
    elif any(k in resume_lower for k in ["bachelor", "b.tech", "b.e.", "b.sc", "b.com", "undergraduate"]):
        edu_level = "Bachelor's degree"
    elif any(k in resume_lower for k in ["diploma", "polytechnic"]):
        edu_level = "Diploma"

    # 6. Project count
    project_verbs = ["built", "developed", "created", "implemented", "designed",
                     "deployed", "architected", "engineered", "launched"]
    project_hits  = sum(1 for v in project_verbs if v in resume_lower)
    # Count lines that look like project titles (short, title-case, near a verb)
    project_count_est = max(
        project_hits // 2,
        len(re.findall(r"(?:project|application|system|platform|app|tool)\b", resume_lower, re.IGNORECASE))
    )

    # 7. Special signals
    has_internship   = any(k in resume_lower for k in ["intern", "internship"])
    has_github       = "github" in resume_lower
    has_open_source  = any(k in resume_lower for k in ["open source", "open-source", "contribution"])
    has_certification = any(k in resume_lower for k in ["certified", "certification", "aws certified",
                                                        "google certified", "azure certified", "coursera",
                                                        "udemy", "nptel"])

    # ── Compose the summary ───────────────────────────────────────
    parts = []

    # Sentence 1: identity + experience
    if role and exp_years > 0:
        parts.append(
            f"{name} is a {role} with approximately {exp_years}+ year{'s' if exp_years != 1 else ''} "
            f"of hands-on experience."
        )
    elif role:
        exp_str = "fresher-level" if exp_years == 0 else f"{exp_years}+ years of"
        parts.append(f"{name} is a {role} with {exp_str} experience.")
    else:
        parts.append(f"{name} is a technology professional with a strong technical background.")

    # Sentence 2: skills
    if skills_found:
        skills_str = ", ".join(s.title() for s in skills_found[:4])
        parts.append(f"Core technical skills include {skills_str}.")
    else:
        parts.append("Demonstrates broad technical competency across multiple domains.")

    # Sentence 3: projects / practical work
    if project_count_est >= 3:
        proj_str = f"Has worked on {project_count_est}+ projects"
    elif project_count_est >= 1:
        proj_str = "Has demonstrated practical project experience"
    else:
        proj_str = "Resume shows some practical work experience"

    extras = []
    if has_internship:     extras.append("internship experience")
    if has_open_source:    extras.append("open-source contributions")
    if has_github:         extras.append("active GitHub profile")
    if has_certification:  extras.append("relevant certifications")

    if extras:
        parts.append(f"{proj_str}, including {', '.join(extras[:2])}.")
    else:
        parts.append(f"{proj_str}.")

    # Sentence 4: education
    if edu_level:
        parts.append(f"Holds a {edu_level} in a relevant field.")

    return " ".join(parts)


# ── Improved resume helpers (rule-based fallback) ────────────

def _generate_improved_resume_gpt(resume_text, job_description, missing_keywords, suggestions):
    missing_list = [k.strip() for k in missing_keywords.split(",") if k.strip()]
    prompt = f"""You are an expert resume writer. Rewrite this resume to be ATS-friendly and tailored for the job.
Resume: {resume_text[:3000]}
Job Description: {job_description[:1500]}
Missing Keywords to add: {', '.join(missing_list)}
Suggestions: {suggestions[:800]}

Respond ONLY with valid JSON (no markdown):
{{"candidateName":"...","professionalSummary":"...","skills":["..."],"experience":[{{"title":"...","company":"...","period":"...","bullets":["..."]}}],"education":[{{"degree":"...","institution":"...","year":"..."}}],"improvements":["..."]}}"""
    try:
        response = openai_client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000, temperature=0.6,
        )
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", response.choices[0].message.content.strip())
        return json.loads(content)
    except Exception as e:
        print(f"GPT improved resume error: {e}")
        return _generate_improved_resume_rule_based(resume_text, job_description, missing_keywords, suggestions)


def _generate_improved_resume_rule_based(resume_text, job_description, missing_keywords, suggestions):
    lines = [l.strip() for l in resume_text.split("\n") if l.strip()]
    candidate_name = lines[0] if lines and "@" not in lines[0] else "Candidate"
    skills = list(extract_keywords(resume_text))
    missing_list = [k.strip() for k in missing_keywords.split(",") if k.strip()]
    all_skills = list(dict.fromkeys(skills + missing_list))[:20]
    top_skills = ", ".join(all_skills[:5]) or "diverse technical skills"
    return {
        "candidateName": candidate_name,
        "professionalSummary": f"Results-driven professional with expertise in {top_skills}. "
                               f"Proven track record of delivering impactful solutions.",
        "skills": [s.title() for s in all_skills],
        "experience": [{"title": "Professional Role", "company": "Company", "period": "Year–Present",
                        "bullets": ["Led key initiatives to improve operational efficiency",
                                    "Collaborated cross-functionally to deliver projects on schedule"]}],
        "education": [],
        "improvements": [
            f"Integrated missing keywords: {', '.join(missing_list[:5])}",
            "Rewrote experience bullets with strong action verbs",
            "Added professional summary targeting the job description",
        ],
    }


if __name__ == "__main__":
    print("\n" + "="*55)
    print("🚀 AI Resume Analyzer ML Service Starting...")
    print(f"   spaCy NER:      {'✅ Loaded' if SPACY_LOADED else '❌ Not loaded'}")
    print(f"   OpenAI GPT:     {'✅ Enabled' if USE_OPENAI else '⚠️  Disabled'}")
    print(f"   Random Forest:  {'✅ Loaded' if RF_LOADED else '⚠️  Not trained (run train_model.py)'}")
    print(f"   Scoring Method: {'RF + TF-IDF' if RF_LOADED else 'TF-IDF only'}")
    print(f"   Listening on:   http://localhost:5000")
    print("="*55 + "\n")
    app.run(host="0.0.0.0", port=5000, debug=True)
