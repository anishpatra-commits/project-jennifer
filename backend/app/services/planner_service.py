from datetime import date, datetime, timedelta
from typing import Any

from app.core.database import get_conn, utc_now_iso


def _today_str() -> str:
    return date.today().isoformat()


def _minutes_to_hhmm(total_minutes: int) -> str:
    h, m = divmod(total_minutes, 60)
    return f"{h:02d}:{m:02d}"


class PlannerService:
    """Academic & project tracker, daily checklist generator, adaptive scheduler, and reminders."""

    # --- Contacts ---
    def add_contact(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO contacts (name, relation, email, phone, whatsapp_id, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["name"],
                    data.get("relation", ""),
                    data.get("email", ""),
                    data.get("phone", ""),
                    data.get("whatsapp_id", ""),
                    data.get("notes", ""),
                    now,
                ),
            )
            cid = cur.lastrowid
            row = conn.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
        return dict(row)

    def list_contacts(self) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM contacts ORDER BY name ASC").fetchall()
        return [dict(r) for r in rows]

    # --- Projects ---
    def add_project(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO projects (title, description, status, deadline, workspace_link, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["title"],
                    data.get("description", ""),
                    data.get("status", "active"),
                    data.get("deadline"),
                    data.get("workspace_link", ""),
                    now,
                    now,
                ),
            )
            pid = cur.lastrowid
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def list_projects(self) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]

    # --- Exams ---
    def add_exam(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO exams (course, title, exam_date, location, syllabus_notes, prep_progress, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["course"],
                    data["title"],
                    data["exam_date"],
                    data.get("location", ""),
                    data.get("syllabus_notes", ""),
                    data.get("prep_progress", 0),
                    now,
                ),
            )
            eid = cur.lastrowid
            row = conn.execute("SELECT * FROM exams WHERE id = ?", (eid,)).fetchone()
        return dict(row)

    def update_exam_progress(self, exam_id: int, prep_progress: int) -> dict[str, Any] | None:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE exams SET prep_progress = ? WHERE id = ?", (prep_progress, exam_id)
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        return dict(row)

    def list_exams(self) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM exams ORDER BY exam_date ASC").fetchall()
        return [dict(r) for r in rows]

    # --- Tasks & Daily Checklist ---
    def add_task(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        is_daily = 1 if data.get("is_daily_checklist") else 0
        c_date = data.get("checklist_date") or (_today_str() if is_daily else None)
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO tasks (title, category, project_id, priority, estimated_minutes, due_date, status, is_daily_checklist, checklist_date, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    data["title"],
                    data.get("category", "general"),
                    data.get("project_id"),
                    data.get("priority", 3),
                    data.get("estimated_minutes", 45),
                    data.get("due_date"),
                    is_daily,
                    c_date,
                    now,
                ),
            )
            tid = cur.lastrowid
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
        return dict(row)

    def list_tasks(self, checklist_date: str | None = None) -> list[dict[str, Any]]:
        with get_conn() as conn:
            if checklist_date:
                rows = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE is_daily_checklist = 1 AND checklist_date = ?
                    ORDER BY CASE status WHEN 'completed' THEN 1 ELSE 0 END, priority DESC, id ASC
                    """,
                    (checklist_date,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY CASE status WHEN 'completed' THEN 1 ELSE 0 END, priority DESC, id DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def update_task_status(self, task_id: int, status: str) -> dict[str, Any] | None:
        completed_at = utc_now_iso() if status == "completed" else None
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?, completed_at = ? WHERE id = ?",
                (status, completed_at, task_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row)

    def delete_task(self, task_id: int) -> bool:
        with get_conn() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def generate_daily_checklist(self, target_date: str | None = None) -> list[dict[str, Any]]:
        """Auto-generates today's prioritized checklist from pending tasks, upcoming exams, and active projects."""
        day = target_date or _today_str()
        now = utc_now_iso()
        with get_conn() as conn:
            # Promote top pending tasks not yet assigned to today's checklist
            conn.execute(
                """
                UPDATE tasks
                SET is_daily_checklist = 1, checklist_date = ?
                WHERE status != 'completed'
                  AND (is_daily_checklist = 0 OR checklist_date IS NULL OR checklist_date < ?)
                  AND id IN (
                      SELECT id FROM tasks WHERE status != 'completed'
                      ORDER BY priority DESC, COALESCE(due_date, '9999-12-31') ASC
                      LIMIT 5
                  )
                """,
                (day, day),
            )

            existing_titles = {
                r["title"]
                for r in conn.execute(
                    "SELECT title FROM tasks WHERE checklist_date = ?", (day,)
                ).fetchall()
            }

            # Add study blocks for exams within 14 days
            exams = conn.execute(
                "SELECT * FROM exams WHERE prep_progress < 100 ORDER BY exam_date ASC LIMIT 3"
            ).fetchall()
            for exam in exams:
                study_title = f"Review {exam['course']}: {exam['title']}"
                if study_title not in existing_titles:
                    conn.execute(
                        """
                        INSERT INTO tasks (title, category, priority, estimated_minutes, due_date, status, is_daily_checklist, checklist_date, created_at)
                        VALUES (?, 'exam_prep', 5, 60, ?, 'pending', 1, ?, ?)
                        """,
                        (study_title, exam["exam_date"], day, now),
                    )
                    existing_titles.add(study_title)

            # Add check-in item for active projects
            projects = conn.execute(
                "SELECT * FROM projects WHERE status = 'active' ORDER BY COALESCE(deadline, '9999-12-31') ASC LIMIT 2"
            ).fetchall()
            for proj in projects:
                proj_title = f"Advance milestone: {proj['title']}"
                if proj_title not in existing_titles:
                    conn.execute(
                        """
                        INSERT INTO tasks (title, category, project_id, priority, estimated_minutes, due_date, status, is_daily_checklist, checklist_date, created_at)
                        VALUES (?, 'project', ?, 4, 60, ?, 'pending', 1, ?, ?)
                        """,
                        (proj_title, proj["id"], proj["deadline"], day, now),
                    )
                    existing_titles.add(proj_title)

        return self.list_tasks(checklist_date=day)

    # --- Adaptive Time-Blocking Schedule ---
    def list_schedule(self, block_date: str | None = None) -> list[dict[str, Any]]:
        day = block_date or _today_str()
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM schedule_blocks WHERE block_date = ? ORDER BY start_time ASC",
                (day,),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_schedule_block(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO schedule_blocks (block_date, start_time, end_time, title, block_type, task_id, energy_level, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
                """,
                (
                    data["block_date"],
                    data["start_time"],
                    data["end_time"],
                    data["title"],
                    data.get("block_type", "focus"),
                    data.get("task_id"),
                    data.get("energy_level", "medium"),
                    now,
                ),
            )
            bid = cur.lastrowid
            row = conn.execute("SELECT * FROM schedule_blocks WHERE id = ?", (bid,)).fetchone()
        return dict(row)

    def generate_adaptive_schedule(
        self, target_date: str | None = None, energy_level: str = "high"
    ) -> list[dict[str, Any]]:
        """Builds a dynamic time-blocked schedule around tasks, breaks, and energy level."""
        day = target_date or _today_str()
        checklist = self.list_tasks(checklist_date=day)
        pending_tasks = [t for t in checklist if t["status"] != "completed"]
        if not pending_tasks:
            pending_tasks = self.generate_daily_checklist(day)
            pending_tasks = [t for t in pending_tasks if t["status"] != "completed"]

        # Sort highest priority first when energy is high; lighter/quick wins first when low
        if energy_level == "low":
            pending_tasks.sort(key=lambda t: (t["estimated_minutes"], -t["priority"]))
        else:
            pending_tasks.sort(key=lambda t: (-t["priority"], t["estimated_minutes"]))

        now_dt = datetime.now()
        start_min = 9 * 60
        if day == _today_str():
            current_min = now_dt.hour * 60 + ((now_dt.minute // 15) + 1) * 15
            start_min = max(start_min, min(current_min, 20 * 60))

        end_limit = 22 * 60
        cursor = start_min
        blocks_to_create: list[dict[str, Any]] = []

        for idx, task in enumerate(pending_tasks[:6]):
            dur = max(25, min(int(task["estimated_minutes"]), 90))
            if cursor + dur > end_limit:
                break
            blocks_to_create.append(
                {
                    "block_date": day,
                    "start_time": _minutes_to_hhmm(cursor),
                    "end_time": _minutes_to_hhmm(cursor + dur),
                    "title": task["title"],
                    "block_type": "deep_work" if task["priority"] >= 4 else "focus",
                    "task_id": task["id"],
                    "energy_level": "high" if task["priority"] >= 4 else "medium",
                }
            )
            cursor += dur
            # Insert a 15-minute recharge break between focus blocks
            if idx < len(pending_tasks) - 1 and cursor + 15 <= end_limit:
                blocks_to_create.append(
                    {
                        "block_date": day,
                        "start_time": _minutes_to_hhmm(cursor),
                        "end_time": _minutes_to_hhmm(cursor + 15),
                        "title": "Recharge & Quick Hydration Break",
                        "block_type": "break",
                        "task_id": None,
                        "energy_level": "low",
                    }
                )
                cursor += 15

        now_iso = utc_now_iso()
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM schedule_blocks WHERE block_date = ? AND status = 'scheduled'",
                (day,),
            )
            for b in blocks_to_create:
                conn.execute(
                    """
                    INSERT INTO schedule_blocks (block_date, start_time, end_time, title, block_type, task_id, energy_level, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
                    """,
                    (
                        b["block_date"],
                        b["start_time"],
                        b["end_time"],
                        b["title"],
                        b["block_type"],
                        b["task_id"],
                        b["energy_level"],
                        now_iso,
                    ),
                )
        return self.list_schedule(day)

    # --- Reminders ---
    def add_reminder(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (title, message, remind_at, priority, source_type, source_id, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    data["title"],
                    data.get("message", ""),
                    data["remind_at"],
                    data.get("priority", "normal"),
                    data.get("source_type", "manual"),
                    data.get("source_id"),
                    now,
                ),
            )
            rid = cur.lastrowid
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return dict(row)

    def list_reminders(self) -> list[dict[str, Any]]:
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM reminders ORDER BY remind_at ASC").fetchall()
        return [dict(r) for r in rows]

    def dismiss_reminder(self, reminder_id: int) -> bool:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = 'dismissed' WHERE id = ?", (reminder_id,)
            )
            return cur.rowcount > 0

    def pop_due_reminders(self) -> list[dict[str, Any]]:
        """Marks due reminders as fired and returns them for real-time in-app delivery."""
        now_local = datetime.now().isoformat(timespec="minutes")
        now_utc = utc_now_iso()
        fired: list[dict[str, Any]] = []
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM reminders WHERE status = 'pending' AND remind_at <= ?",
                (now_local,),
            ).fetchall()
            for r in rows:
                conn.execute(
                    "UPDATE reminders SET status = 'fired', fired_at = ? WHERE id = ?",
                    (now_utc, r["id"]),
                )
                item = dict(r)
                item["status"] = "fired"
                item["fired_at"] = now_utc
                fired.append(item)

            # Also emit proactive exam alerts if within 48 hours and not already queued
            upcoming_cutoff = (datetime.now() + timedelta(hours=48)).isoformat(timespec="minutes")
            exams = conn.execute(
                "SELECT * FROM exams WHERE exam_date <= ? AND exam_date >= ?",
                (upcoming_cutoff, date.today().isoformat()),
            ).fetchall()
            for exam in exams:
                existing = conn.execute(
                    "SELECT id FROM reminders WHERE source_type = 'exam_alert' AND source_id = ?",
                    (exam["id"],),
                ).fetchone()
                if not existing:
                    cur = conn.execute(
                        """
                        INSERT INTO reminders (title, message, remind_at, priority, source_type, source_id, status, fired_at, created_at)
                        VALUES (?, ?, ?, 'urgent', 'exam_alert', ?, 'fired', ?, ?)
                        """,
                        (
                            f"Upcoming Exam: {exam['course']}",
                            f"{exam['title']} on {exam['exam_date']}. Prep is at {exam['prep_progress']}%.",
                            now_local,
                            exam["id"],
                            now_utc,
                            now_utc,
                        ),
                    )
                    row = conn.execute("SELECT * FROM reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
                    fired.append(dict(row))
        return fired
