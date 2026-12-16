"""The hard-coded Phase 1 quiz.

Picked to exercise the rules: 2-, 3- and 4-option questions, 10/15/20 s limits,
and one 2000-point question. `correct` holds option indexes.
"""

DEMO_QUIZ = {
    "title": "Tech & Web Trivia",
    "category": "tech",
    "questions": [
        {
            "text": "What does HTML stand for?",
            "options": [
                "HyperText Markup Language",
                "HighText Machine Language",
                "Hyperlink and Text Management Language",
                "Home Tool Markup Language",
            ],
            "correct": [0],
            "time_limit": 20,
            "points": 1000,
        },
        {
            "text": "True or false: Java and JavaScript are the same language.",
            "options": ["True", "False"],
            "correct": [1],
            "time_limit": 10,
            "points": 1000,
        },
        {
            "text": 'Which HTTP status code means "Not Found"?',
            "options": ["200", "404", "500"],
            "correct": [1],
            "time_limit": 15,
            "points": 1000,
        },
        {
            "text": "Which CSS property changes the text color?",
            "options": ["font-color", "text-color", "color", "foreground"],
            "correct": [2],
            "time_limit": 15,
            "points": 1000,
        },
        {
            "text": "Which protocol keeps your connection to a website encrypted?",
            "options": ["FTP", "HTTPS", "SMTP", "Telnet"],
            "correct": [1],
            "time_limit": 20,
            "points": 2000,
        },
    ],
}
