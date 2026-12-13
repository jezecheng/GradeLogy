from html.parser import HTMLParser
from pathlib import Path
import re

import app as a


class _WrongQuestionCardsParser(HTMLParser):
    """Capture card attributes and text within each flip face."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards = []
        self.current = None
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and "data-qid" in attrs:
            self.current = {"attrs": attrs, "elements": [], "text": [],
                            "front": [], "back": []}
            self.cards.append(self.current)
            self.stack = []
        if self.current is None:
            return

        self.current["elements"].append((tag, attrs))
        face = "front" if "data-wq-flip-front" in attrs else (
            "back" if "data-wq-flip-back" in attrs else None)
        self.stack.append((tag, face))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.current is None:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag == "article":
            self.current = None
            self.stack = []

    def handle_data(self, data):
        if self.current is None:
            return
        self.current["text"].append(data)
        face = next((face for _, face in reversed(self.stack) if face), None)
        if face:
            self.current[face].append(data)


def _cards(html):
    parser = _WrongQuestionCardsParser()
    parser.feed(html)
    return parser.cards


def _homework_card(html, question_id="40"):
    return next(card for card in _cards(html)
                if card["attrs"].get("data-qid") == question_id
                and card["attrs"].get("data-source-type") == "homework")


def _marked_element(card, marker):
    return next(attrs for _, attrs in card["elements"] if marker in attrs)


def test_homework_reference_answer_and_solution_are_on_hidden_flip_back(
        teaching_app, client_for):
    answer = "FLASHCARDANSWER40"
    solution = "FLASHCARDSOLUTION40"
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE questions SET standard_answer=?,ai_comment=? WHERE id=40",
                   (answer, solution))
        db.commit()

    html = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    card = _homework_card(html)
    open_button = _marked_element(card, "data-wq-flip-open")
    back = _marked_element(card, "data-wq-flip-back")
    assert "hidden" in open_button
    assert "hidden" in back
    assert open_button["type"] == "button"
    assert open_button["aria-controls"] == back["id"]
    assert open_button["aria-expanded"] == "false"
    assert "标准答案" in "".join(card["back"])
    assert answer in "".join(card["back"])
    assert solution in "".join(card["back"])
    assert solution not in "".join(card["front"])
    assert "解析" in "".join(card["back"])


def test_homework_without_reference_content_has_no_flip_controls(client_for, teaching_app):
    html = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    card = _homework_card(html)
    assert any("data-wq-answer-missing" in attrs for _, attrs in card["elements"])
    assert "暂无可翻阅的答案或解析" in "".join(card["text"])
    assert not any("data-wq-flip-open" in attrs for _, attrs in card["elements"])
    assert not any("data-wq-flip-back" in attrs for _, attrs in card["elements"])


def test_manual_answer_is_shown_on_hidden_unverified_flip_back(teaching_app, client_for):
    answer = "MANUALREFERENCEANSWER3"
    with teaching_app.app_context():
        db = a.get_db()
        question_id = db.execute(
            "INSERT INTO student_manual_wrong_questions"
            "(student_id,course_id,subject,source_no,stem,answer) "
            "VALUES(3,10,'数学','manual-flashcard','MANUALFLASHCARDSTEM',?)",
            (answer,),
        ).lastrowid
        db.commit()

    html = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    card = next(card for card in _cards(html)
                if card["attrs"].get("data-qid") == str(question_id)
                and card["attrs"].get("data-source-type") == "manual")
    back = _marked_element(card, "data-wq-flip-back")
    assert "hidden" in back
    assert answer in "".join(card["back"])
    assert "AI 参考答案（未核验）" in "".join(card["back"])


def test_homework_reference_answer_is_not_exposed_to_another_student(
        teaching_app, client_for):
    private_answer = "PRIVATEOWNERANSWER40"
    with teaching_app.app_context():
        db = a.get_db()
        db.execute("UPDATE questions SET standard_answer=? WHERE id=40", (private_answer,))
        db.commit()

    html = client_for(4).get("/student/wrong-questions").get_data(as_text=True)
    assert private_answer not in html
    assert not any(card["attrs"].get("data-qid") == "40" for card in _cards(html))


def test_flip_assets_are_referenced_and_javascript_is_network_free(client_for):
    html = client_for(3).get("/student/wrong-questions").get_data(as_text=True)
    assert 'href="/static/student_wrong_question_flashcards.css"' in html
    assert 'src="/static/student_wrong_question_flashcards.js"' in html

    js_path = Path(__file__).resolve().parents[1] / "static" / \
        "student_wrong_question_flashcards.js"
    javascript = js_path.read_text(encoding="utf-8")
    network_api = re.compile(
        r"\bfetch\s*\(|\bXMLHttpRequest\b|\bsendBeacon\s*\(|"
        r"\bWebSocket\b|\bEventSource\b|\baxios\b|\.ajax\s*\(",
        re.IGNORECASE,
    )
    assert not network_api.search(javascript)
