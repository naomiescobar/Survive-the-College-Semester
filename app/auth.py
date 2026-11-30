import random

from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash, check_password_hash
from mysql.connector import IntegrityError
from .db import get_db

auth = Blueprint("auth", __name__)

# ---------------------------------------------------------------------------
# Game settings (tweak these to tune the game)
# ---------------------------------------------------------------------------
TOTAL_WEEKS = 16
ACTIONS_PER_WEEK = 3
BASE_EVENT_CHANCE = 15   # percent chance of an event after the first action of a week
EVENT_CHANCE_STEP = 10   # chance goes up by this much after every action with no event

WEEKLY_EXPENSES = 50     # bills charged when a new week begins
OVERDUE_STRESS = 10      # extra stress if you can't cover the bills
HOMEWORK_DECAY = 10      # new assignments pile up every week

MIDTERM_WEEK = 8         # midterm happens at the end of this week
MIDTERM_WEIGHT = 0.4     # final grade = 40% midterm + 60% final exam
FINAL_WEIGHT = 0.6

STAT_KEYS = ("energy", "money", "stress", "homework", "attendance")
STAT_LABELS = {
    "energy": "Energy",
    "money": "Money",
    "stress": "Stress",
    "homework": "Homework",
    "attendance": "Attendance",
}

# What each action does to the player's stats
ACTIONS = {
    "study": {"energy": -15, "stress": 5, "homework": 20},
    "work": {"energy": -20, "money": 60, "stress": 10},
    "sleep": {"energy": 25, "stress": -10},
    "skip_class": {"energy": 5, "stress": 5, "attendance": -15},
}

# Minimum energy needed for each action (you can't study when you're exhausted)
ENERGY_COSTS = {
    name: max(0, -effects.get("energy", 0)) for name, effects in ACTIONS.items()
}

MESSAGES = {
    "study": "You studied for 2 hours. Your homework improved!",
    "work": "You completed a work shift and earned $60!",
    "sleep": "You got some rest. Your energy recovered!",
    "skip_class": "You skipped class. Your attendance suffered!",
}

# Game over screens, keyed by the reason the game ended
GAME_OVER_SCREENS = {
    "stress": {
        "title": "💥 Burnout!",
        "text": "Your stress hit 100%. You couldn't take any more and had to take a leave of absence.",
    },
    "attendance": {
        "title": "📉 Failed Out!",
        "text": "Your attendance hit 0%. The university has dropped you from your classes.",
    },
}

# A short comment for each letter grade on the ending screen
GRADE_COMMENTS = {
    "A": "Dean's list material. Outstanding!",
    "B": "Solid work. You balanced life and school well.",
    "C": "You passed with an average grade. Not bad!",
    "D": "You scraped by. Barely.",
    "F": "You survived the semester, but you failed your classes.",
}

# Random events. Each action has its own pool, and every event gives the
# player an A/B choice where each option trades one stat for another.
EVENTS = {
    "study": [
        {
            "title": "Pop quiz!",
            "text": "Your professor announces a surprise quiz on the material you just reviewed.",
            "a": {
                "label": "Give it your full focus",
                "effects": {"energy": -10, "homework": 10},
                "result": "You aced the quiz, but it wore you out.",
            },
            "b": {
                "label": "Wing it and save your energy",
                "effects": {"stress": 10, "homework": 5},
                "result": "You scraped by, but the uncertainty has you on edge.",
            },
        },
        {
            "title": "Laptop crash",
            "text": "Your laptop freezes right before you saved your assignment.",
            "a": {
                "label": "Redo it from scratch",
                "effects": {"energy": -15, "homework": 10},
                "result": "You rebuilt it from memory. Exhausting, but it's done.",
            },
            "b": {
                "label": "Email the professor for an extension",
                "effects": {"stress": 10},
                "result": "The professor said maybe. Now you wait, anxiously.",
            },
        },
    ],
    "work": [
        {
            "title": "Regular customer",
            "text": "A regular offers a big tip if you stay late and help them out.",
            "a": {
                "label": "Stay late",
                "effects": {"money": 30, "energy": -15, "stress": 5},
                "result": "The tip was great, but you're dragging.",
            },
            "b": {
                "label": "Clock out on time",
                "effects": {"energy": 5, "stress": -5},
                "result": "You went home on time and felt a little better.",
            },
        },
        {
            "title": "Cover a shift?",
            "text": "A coworker begs you to cover their shift this weekend.",
            "a": {
                "label": "Cover it",
                "effects": {"money": 40, "energy": -20, "stress": 5},
                "result": "Extra cash in your pocket, but you're beat.",
            },
            "b": {
                "label": "Politely decline",
                "effects": {"energy": 5, "stress": 5},
                "result": "You got some rest, but you feel a little guilty.",
            },
        },
    ],
    "sleep": [
        {
            "title": "Roommate party!",
            "text": "Your roommate is having a party while you're trying to sleep.",
            "a": {
                "label": "Ignore it and try to sleep",
                "effects": {"energy": -10, "stress": 5},
                "result": "You barely slept through the noise.",
            },
            "b": {
                "label": "Tell your roommate to turn it down",
                "effects": {"energy": -5, "stress": 10},
                "result": "They turned it down, but the argument stressed you out.",
            },
        },
        {
            "title": "Overslept!",
            "text": "You wake up and realize you're about to be late for class.",
            "a": {
                "label": "Rush to class",
                "effects": {"energy": -10, "stress": 10},
                "result": "You made it just in time, heart pounding.",
            },
            "b": {
                "label": "Skip it and keep sleeping",
                "effects": {"energy": 10, "attendance": -10},
                "result": "Sleep was great. Your attendance record wasn't.",
            },
        },
    ],
    "skip_class": [
        {
            "title": "Attendance was taken",
            "text": "A friend texts you: the professor took attendance today.",
            "a": {
                "label": "Email the professor with an excuse",
                "effects": {"stress": 10, "attendance": 5},
                "result": "The professor bought it, but lying was stressful.",
            },
            "b": {
                "label": "Accept the consequences",
                "effects": {"attendance": -10},
                "result": "You took the hit to your attendance.",
            },
        },
        {
            "title": "Lunch invite",
            "text": "Since you're free, your friends invite you out to lunch.",
            "a": {
                "label": "Go out with them",
                "effects": {"money": -20, "stress": -10},
                "result": "Lunch was fun and you feel a lot lighter.",
            },
            "b": {
                "label": "Stay in and catch up on homework",
                "effects": {"energy": -10, "homework": 10},
                "result": "You made the most of your free time.",
            },
        },
    ],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def rounded(value):
    """Round half up (Python's round() rounds .5 to the nearest even number)."""
    return int(value + 0.5)


def exam_score(homework, attendance):
    """Exam score: 60% homework progress + 40% attendance."""
    return rounded(0.6 * homework + 0.4 * attendance)


def letter_grade(score):
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def describe_effects(effects):
    """Turn {'energy': -10, 'stress': 5} into 'Energy -10 | Stress +5'."""
    parts = []
    for key in STAT_KEYS:
        value = effects.get(key, 0)
        if value == 0:
            continue
        if key == "money":
            sign = "+" if value > 0 else "-"
            parts.append(f"Money {sign}${abs(value)}")
        else:
            parts.append(f"{STAT_LABELS[key]} {value:+d}")
    return " | ".join(parts)


def get_game_over_reason(stress, attendance):
    """Return 'stress' or 'attendance' if the game is lost, otherwise None."""
    if stress >= 100:
        return "stress"
    if attendance <= 0:
        return "attendance"
    return None


def get_pending_event(pending):
    """Look up the event stored in the session. Returns None if invalid."""
    if not pending:
        return None
    try:
        return EVENTS[pending["action"]][pending["index"]]
    except (KeyError, IndexError, TypeError):
        return None


def build_warnings(player):
    """Warning banners for stats that are getting dangerous."""
    warnings = []
    if player["stress"] >= 80:
        warnings.append("😰 Stress is critical! At 100% it's game over. Get some sleep.")
    if 0 < player["attendance"] <= 30:
        warnings.append("🏫 Attendance is critical! At 0% you fail out. Stop skipping class.")
    if player["energy"] < min(c for c in ENERGY_COSTS.values() if c > 0):
        warnings.append("😴 You're too tired to study or work. Sleep first!")
    if player["money"] < WEEKLY_EXPENSES:
        warnings.append(
            f"💸 You can't cover next week's ${WEEKLY_EXPENSES} in bills. Work a shift!"
        )
    return warnings


def apply_stat_changes(cur, player_id, effects):
    """Apply stat changes to a player, keeping every stat within its limits."""
    cur.execute(
        """
        UPDATE players
        SET
            energy = GREATEST(0, LEAST(100, energy + %s)),
            money = GREATEST(0, money + %s),
            stress = GREATEST(0, LEAST(100, stress + %s)),
            homework = GREATEST(0, LEAST(100, homework + %s)),
            attendance = GREATEST(0, LEAST(100, attendance + %s))
        WHERE player_id = %s
        """,
        (
            effects.get("energy", 0),
            effects.get("money", 0),
            effects.get("stress", 0),
            effects.get("homework", 0),
            effects.get("attendance", 0),
            player_id,
        ),
    )


def advance_week_if_done(cur, player_id):
    """
    If the player is out of actions and it isn't the final week, start the
    next week: refill actions, charge the weekly bills, let homework pile up,
    and run the midterm if this was the midterm week.

    Returns a dict describing what happened, or None if the week did not
    advance. Safe to call at any time: it does nothing if the conditions
    aren't met, and it never advances a game that is already over
    (stress 100 or attendance 0). Needs a dictionary cursor.
    """
    cur.execute(
        """
        SELECT semester_week, money, homework, attendance
        FROM players
        WHERE player_id = %s
          AND actions_left = 0
          AND semester_week < %s
          AND stress < 100
          AND attendance > 0
        """,
        (player_id, TOTAL_WEEKS),
    )
    before = cur.fetchone()
    if before is None:
        return None

    money = float(before["money"])
    short = money < WEEKLY_EXPENSES
    homework_lost = min(before["homework"], HOMEWORK_DECAY)

    # The midterm is graded on the stats the player has right now,
    # before this week's bills and new assignments hit.
    midterm = None
    if before["semester_week"] == MIDTERM_WEEK:
        midterm = exam_score(before["homework"], before["attendance"])

    cur.execute(
        """
        UPDATE players
        SET semester_week = semester_week + 1,
            actions_left = %s,
            event_chance = %s,
            money = GREATEST(0, money - %s),
            stress = LEAST(100, stress + %s),
            homework = GREATEST(0, homework - %s),
            midterm_score = COALESCE(%s, midterm_score)
        WHERE player_id = %s
          AND actions_left = 0
          AND semester_week < %s
          AND stress < 100
          AND attendance > 0
        """,
        (
            ACTIONS_PER_WEEK,
            BASE_EVENT_CHANCE,
            WEEKLY_EXPENSES,
            OVERDUE_STRESS if short else 0,
            HOMEWORK_DECAY,
            midterm,
            player_id,
            TOTAL_WEEKS,
        ),
    )
    if cur.rowcount == 0:
        return None

    return {
        "week": before["semester_week"] + 1,
        "midterm": midterm,
        "short": short,
        "homework_lost": homework_lost,
    }


def announce_new_week(result):
    """Flash the messages that go with the start of a new week."""
    if result["midterm"] is not None:
        score = result["midterm"]
        flash(f"📝 Midterm exam results: {score}% ({letter_grade(score)}).", "info")
    if result["short"]:
        flash(
            f"💸 You couldn't cover this week's ${WEEKLY_EXPENSES} in bills. "
            f"Stress +{OVERDUE_STRESS}!",
            "warning",
        )
    else:
        flash(f"💸 Weekly bills paid: -${WEEKLY_EXPENSES}.", "info")
    if result["homework_lost"] > 0:
        flash(
            f"📚 New assignments piled up: homework -{result['homework_lost']}.",
            "info",
        )
    flash(f"📅 Week {result['week']} begins!", "success")


def finalize_semester(cur, player_id, player):
    """
    Work out the final grade once the semester is over. The score is saved
    (and added to the run history) exactly once per run.
    """
    final_exam = exam_score(player["homework"], player["attendance"])
    midterm = player["midterm_score"] if player["midterm_score"] is not None else final_exam

    if player["final_score"] is not None:
        score = player["final_score"]
    else:
        score = rounded(MIDTERM_WEIGHT * midterm + FINAL_WEIGHT * final_exam)
        # The "final_score IS NULL" check stops a double-save if the page
        # is loaded twice at once.
        cur.execute(
            "UPDATE players SET final_score = %s WHERE player_id = %s AND final_score IS NULL",
            (score, player_id),
        )
        if cur.rowcount == 1:
            cur.execute(
                "INSERT INTO results (player_id, final_score) VALUES (%s, %s)",
                (player_id, score),
            )

    letter = letter_grade(score)
    return {
        "midterm": midterm,
        "final_exam": final_exam,
        "score": score,
        "letter": letter,
        "comment": GRADE_COMMENTS[letter],
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@auth.route("/")
def home():
    return redirect(url_for("auth.login"))

@auth.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        username = request.form["username"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        confirm = request.form["confirm_password"]

        if password != confirm:
            flash("Passwords do not match.", "danger")
            return render_template("signup.html")

        db = get_db()
        cur = db.cursor()
        try:
            cur.execute(
                "INSERT INTO players (username, email, password_hash) VALUES (%s, %s, %s)",
                (username, email, generate_password_hash(password)),
            )
            db.commit()
        except IntegrityError:
            flash("That username or email is already taken.", "danger")
            return render_template("signup.html")
        finally:
            cur.close()
            db.close()

        flash("Account created. Please sign in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("signup.html")

@auth.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]

        db = get_db()
        cur = db.cursor()
        cur.execute(
            "SELECT player_id, username, password_hash FROM players WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
        cur.close()
        db.close()

        if row and check_password_hash(row[2], password):
            session["player_id"] = row[0]
            session["username"] = row[1]
            return redirect(url_for("auth.dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")

@auth.route("/dashboard")
def dashboard():
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    # Is the player in the middle of a random event?
    event = get_pending_event(session.get("pending_event"))
    if event is None:
        session.pop("pending_event", None)

    db = get_db()
    cur = db.cursor(dictionary=True)

    try:
        # Safety net: if a player is out of actions with no event pending
        # (for example, they logged out mid-event), move them to the next week.
        # (This does nothing if the game is already over.)
        if event is None:
            week_result = advance_week_if_done(cur, session["player_id"])
            if week_result is not None:
                db.commit()
                announce_new_week(week_result)

        cur.execute(
            """
            SELECT username, energy, money, stress, homework,
                   attendance, semester_week, actions_left,
                   midterm_score, final_score
            FROM players
            WHERE player_id = %s
            """,
            (session["player_id"],),
        )
        player = cur.fetchone()

        if player is None:
            session.clear()
            flash("Please sign in again.", "warning")
            return redirect(url_for("auth.login"))

        # Has the player lost? (stress at 100 or attendance at 0)
        game_over = None
        reason = get_game_over_reason(player["stress"], player["attendance"])
        if reason is not None:
            game_over = GAME_OVER_SCREENS[reason]
            # Nothing left to respond to once the game is over
            session.pop("pending_event", None)
            event = None

        # The semester is complete once the final week has no actions left
        semester_complete = (
            game_over is None
            and event is None
            and player["semester_week"] >= TOTAL_WEEKS
            and player["actions_left"] <= 0
        )

        # Final grade (saved to the run history the first time it's worked out)
        results = None
        if semester_complete:
            results = finalize_semester(cur, session["player_id"], player)
            db.commit()
    finally:
        cur.close()
        db.close()

    # Build what the template needs to show the event card
    event_view = None
    if event is not None:
        event_view = {
            "title": event["title"],
            "text": event["text"],
            "options": [
                (key, event[key]["label"], describe_effects(event[key]["effects"]))
                for key in ("a", "b")
            ],
        }

    # Warning banners only matter while the game is still being played
    warnings = []
    if game_over is None and not semester_complete:
        warnings = build_warnings(player)

    # Reminder of the next exam
    if player["semester_week"] <= MIDTERM_WEEK:
        milestone = f"📝 Midterm exam at the end of Week {MIDTERM_WEEK}"
    else:
        milestone = f"🎓 Final exam at the end of Week {TOTAL_WEEKS}"

    return render_template(
        "dashboard.html",
        player=player,
        event=event_view,
        game_over=game_over,
        semester_complete=semester_complete,
        results=results,
        warnings=warnings,
        milestone=milestone,
        actions_per_week=ACTIONS_PER_WEEK,
        energy_costs=ENERGY_COSTS,
        weekly_expenses=WEEKLY_EXPENSES,
    )

@auth.route("/history")
def history():
    """The player's own finished semesters, newest first."""
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    db = get_db()
    cur = db.cursor(dictionary=True)

    try:
        cur.execute(
            """
            SELECT result_id, final_score, completed_at
            FROM results
            WHERE player_id = %s
            ORDER BY completed_at DESC, result_id DESC
            """,
            (session["player_id"],),
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        db.close()

    total = len(rows)
    scores = [row["final_score"] for row in rows]
    best = max(scores) if scores else None

    # Rows are newest first, so the "previous" run is the next row down
    runs = []
    for index, row in enumerate(rows):
        score = row["final_score"]
        older = rows[index + 1]["final_score"] if index + 1 < total else None
        runs.append({
            "number": total - index,
            "score": score,
            "letter": letter_grade(score),
            "when": row["completed_at"].strftime("%b %d, %Y · %I:%M %p"),
            "change": None if older is None else score - older,
            "is_best": score == best,
        })

    summary = None
    trend = []
    if rows:
        summary = {
            "count": total,
            "best": best,
            "best_letter": letter_grade(best),
            "average": rounded(sum(scores) / total),
            "latest": scores[0],
        }
        # The last 12 runs for the chart, oldest to newest
        trend = list(reversed(runs[:12]))

    return render_template("history.html", runs=runs, summary=summary, trend=trend)

@auth.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@auth.route("/next-week", methods=["POST"])
def next_week():
    """End the current week early: forfeit any unused actions and move on."""
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    # Players must answer a pending event before doing anything else
    if get_pending_event(session.get("pending_event")) is not None:
        flash("Respond to the event first!", "warning")
        return redirect(url_for("auth.dashboard"))

    db = get_db()
    cur = db.cursor(dictionary=True)
    message, category = None, "info"
    week_result = None
    ended_final_week = False

    try:
        cur.execute(
            "SELECT actions_left, stress, attendance FROM players WHERE player_id = %s",
            (session["player_id"],),
        )
        state = cur.fetchone()

        if state is None:
            session.clear()
            flash("Please sign in again.", "warning")
            return redirect(url_for("auth.login"))

        if get_game_over_reason(state["stress"], state["attendance"]) is not None:
            message = "Your game is over. Reset the game to try again."
            category = "danger"
        elif state["actions_left"] <= 0:
            message = "There are no actions left to skip this week."
            category = "warning"
        else:
            # Forfeit the remaining actions, then roll over to the next week
            cur.execute(
                "UPDATE players SET actions_left = 0 WHERE player_id = %s",
                (session["player_id"],),
            )
            week_result = advance_week_if_done(cur, session["player_id"])
            db.commit()
            # Week 16 has no next week, so ending it finishes the semester
            ended_final_week = week_result is None
    finally:
        cur.close()
        db.close()

    if message:
        flash(message, category)
    elif week_result is not None:
        flash("You ended the week early.", "info")
        announce_new_week(week_result)
    elif ended_final_week:
        flash("You ended the final week early. The semester is over!", "info")

    return redirect(url_for("auth.dashboard"))


@auth.route("/action/<action_name>", methods=["POST"])
def game_action(action_name):
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    # Players must answer a pending event before doing anything else
    if get_pending_event(session.get("pending_event")) is not None:
        flash("Respond to the event first!", "warning")
        return redirect(url_for("auth.dashboard"))

    if action_name not in ACTIONS:
        flash("Invalid game action.", "danger")
        return redirect(url_for("auth.dashboard"))

    db = get_db()
    cur = db.cursor(dictionary=True)
    new_event_index = None
    week_result = None

    try:
        cur.execute(
            """
            SELECT actions_left, event_chance, stress, attendance, energy
            FROM players
            WHERE player_id = %s
            """,
            (session["player_id"],),
        )
        state = cur.fetchone()

        if state is None:
            session.clear()
            flash("Please sign in again.", "warning")
            return redirect(url_for("auth.login"))

        # No more moves once the game is lost
        if get_game_over_reason(state["stress"], state["attendance"]) is not None:
            flash("Your game is over. Reset the game to try again.", "danger")
            return redirect(url_for("auth.dashboard"))

        if state["actions_left"] <= 0:
            flash("You have no actions left. The semester is over!", "warning")
            return redirect(url_for("auth.dashboard"))

        # Too tired to study or work?
        needed = ENERGY_COSTS[action_name]
        if state["energy"] < needed:
            flash(
                f"You're too tired for that. You need at least {needed}% energy. "
                "Try sleeping first!",
                "warning",
            )
            return redirect(url_for("auth.dashboard"))

        # 1. Apply the action's stat changes
        apply_stat_changes(cur, session["player_id"], ACTIONS[action_name])

        # 2. Did that action end the game?
        cur.execute(
            "SELECT stress, attendance FROM players WHERE player_id = %s",
            (session["player_id"],),
        )
        after = cur.fetchone()
        game_lost = get_game_over_reason(after["stress"], after["attendance"]) is not None

        # 3. Roll for a random event (skipped if the game just ended)
        event_fired = False
        if game_lost:
            new_chance = state["event_chance"]
        else:
            event_fired = random.randint(1, 100) <= state["event_chance"]
            if event_fired:
                new_chance = BASE_EVENT_CHANCE
                new_event_index = random.randrange(len(EVENTS[action_name]))
            else:
                new_chance = min(100, state["event_chance"] + EVENT_CHANCE_STEP)

        # 4. Use up one action point and save the new event chance
        cur.execute(
            """
            UPDATE players
            SET actions_left = actions_left - 1,
                event_chance = %s
            WHERE player_id = %s
            """,
            (new_chance, session["player_id"]),
        )

        # 5. If that was the last action and no event fired, the week ends now.
        # (If an event fired, the week ends after the player responds to it.
        # A lost game never advances.)
        if not event_fired:
            week_result = advance_week_if_done(cur, session["player_id"])

        db.commit()
    finally:
        cur.close()
        db.close()

    flash(MESSAGES[action_name], "success")

    if new_event_index is not None:
        session["pending_event"] = {"action": action_name, "index": new_event_index}
    elif week_result is not None:
        announce_new_week(week_result)

    return redirect(url_for("auth.dashboard"))


@auth.route("/event/<choice>", methods=["POST"])
def resolve_event(choice):
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    event = get_pending_event(session.get("pending_event"))
    if event is None:
        session.pop("pending_event", None)
        flash("There's no event to respond to.", "warning")
        return redirect(url_for("auth.dashboard"))

    if choice not in ("a", "b"):
        flash("Invalid choice.", "danger")
        return redirect(url_for("auth.dashboard"))

    option = event[choice]

    db = get_db()
    cur = db.cursor(dictionary=True)

    try:
        apply_stat_changes(cur, session["player_id"], option["effects"])
        # The action that triggered this event may have been the week's last one
        # (this does nothing if the event just ended the game)
        week_result = advance_week_if_done(cur, session["player_id"])
        db.commit()
    finally:
        cur.close()
        db.close()

    session.pop("pending_event", None)
    flash(option["result"], "info")
    if week_result is not None:
        announce_new_week(week_result)

    return redirect(url_for("auth.dashboard"))


@auth.route("/reset", methods=["POST"])
def reset_game():
    if "player_id" not in session:
        return redirect(url_for("auth.login"))

    db = get_db()
    cur = db.cursor()

    try:
        # Completed runs stay in the results table; only the current run resets
        cur.execute(
            """
            UPDATE players
            SET energy = 100,
                money = 500.00,
                stress = 0,
                homework = 0,
                attendance = 100,
                semester_week = 1,
                actions_left = %s,
                event_chance = %s,
                midterm_score = NULL,
                final_score = NULL
            WHERE player_id = %s
            """,
            (ACTIONS_PER_WEEK, BASE_EVENT_CHANCE, session["player_id"]),
        )
        db.commit()
    finally:
        cur.close()
        db.close()

    session.pop("pending_event", None)
    flash("Your game has been reset. Good luck!", "info")
    return redirect(url_for("auth.dashboard"))