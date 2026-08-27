from datetime import datetime
import random
import sqlite3
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

DB_PATH = str(Path(__file__).with_name("lottery.db"))
OPAP_GAME_IDS = {"joker": 5104, "lotto": 5103}
AUTO_SYNC_MINUTES = 15


class LotteryFrequencyAnalyzer:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        self.init_database()

    def init_database(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS draws (
                    game_type TEXT NOT NULL,
                    draw_id INTEGER NOT NULL,
                    draw_date TEXT NOT NULL,
                    num1 INTEGER,
                    num2 INTEGER,
                    num3 INTEGER,
                    num4 INTEGER,
                    num5 INTEGER,
                    extra INTEGER,
                    PRIMARY KEY (game_type, draw_id)
                )
                """
            )
            cursor = conn.execute("PRAGMA table_info(draws)")
            columns = [col[1] for col in cursor.fetchall()]
            if "extra" not in columns:
                conn.execute("ALTER TABLE draws ADD COLUMN extra INTEGER")

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_draws_recent "
                "ON draws(game_type, draw_date DESC, draw_id DESC)"
            )

    @staticmethod
    def _headers():
        return {
            "User-Agent": "Mozilla/5.0 LotteryAnalyzer/1.0",
            "Accept": "application/json",
        }

    @staticmethod
    def _format_draw_time(value):
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000).strftime("%Y-%m-%d %H:%M:%S")
        if value:
            return str(value).replace("T", " ")[:19]
        return ""

    @staticmethod
    def _extract_numbers(draw):
        winning = draw.get("winningNumbers") or {}
        numbers = winning.get("list") or []
        bonus = winning.get("bonus") or []
        
        if not numbers:
            results = draw.get("results") or {}
            if isinstance(results, dict):
                winning = results.get("winning") or results
                numbers = winning.get("numbers") or winning.get("list") or []
                bonus = winning.get("extraNumbers") or winning.get("bonus") or []
            elif isinstance(results, list):
                numbers = results
        if not numbers:
            numbers = draw.get("numbers") or []
            
        sorted_nums = sorted(int(n) for n in numbers)
        extra_num = int(bonus[0]) if bonus else None
        return sorted_nums, extra_num

    def sync_opap_data(self, game_type):
        game_id = OPAP_GAME_IDS[game_type]
        session = requests.Session()
        headers = self._headers()
        
        url = f"https://api.opap.gr/draws/v3.0/{game_id}/last/100"
        
        try:
            response = session.get(url, headers=headers, timeout=30)
            response.raise_for_status()
            data = response.json()
            draws = data if isinstance(data, list) else data.get("content", [])
        except (requests.RequestException, ValueError) as exc:
            return False, f"Αποτυχία λήψης από τον ΟΠΑΠ: {exc}", None

        saved = 0
        with sqlite3.connect(self.db_path) as conn:
            for draw in draws:
                draw_id = draw.get("drawId") or draw.get("drawNo")
                dtime = self._format_draw_time(draw.get("drawTime"))
                numbers, extra = self._extract_numbers(draw)
                
                if draw_id is not None and len(numbers) >= 5:
                    five = (numbers + [None] * 5)[:5]
                    conn.execute(
                        """
                        INSERT INTO draws
                        (game_type, draw_id, draw_date, num1, num2, num3, num4, num5, extra)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(game_type, draw_id) DO UPDATE SET
                            draw_date=excluded.draw_date, num1=excluded.num1,
                            num2=excluded.num2, num3=excluded.num3, num4=excluded.num4,
                            num5=excluded.num5, extra=excluded.extra
                        """,
                        (game_type, int(draw_id), dtime, *five, extra),
                    )
                    saved += 1

        sync_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if saved == 0:
            return False, "Ο ΟΠΑΠ απάντησε, αλλά δεν βρέθηκαν ολοκληρωμένες κληρώσεις.", sync_time
        return True, f"Ενημερώθηκαν επιτυχώς {saved} κληρώσεις {game_type.upper()}.", sync_time

    def load_draws(self, game_type):
        query = """
            SELECT * FROM draws
            WHERE game_type = ?
            ORDER BY draw_date DESC, draw_id DESC
        """
        with sqlite3.connect(self.db_path) as conn:
            return pd.read_sql_query(query, conn, params=(game_type,))

    def get_appearance_counts(self, df, number_cols, intervals=(5, 10, 15, 20)):
        if df.empty:
            return pd.DataFrame(columns=["number"] + [f"freq_{i}" for i in intervals] + ["history"])
        
        rows = []
        numbers = sorted({int(v) for col in number_cols for v in df[col].dropna()})

        for number in numbers:
            row = {"number": number}
            for interval in intervals:
                row[f"freq_{interval}"] = sum(
                    number in [int(r[c]) for c in number_cols if pd.notna(r[c])]
                    for _, r in df.head(interval).iterrows()
                )
            
            offsets = []
            for index in range(1, min(20, len(df) - 1) + 1):
                nums = [int(df.iloc[index][c]) for c in number_cols if pd.notna(df.iloc[index][c])]
                if number in nums:
                    offsets.append(f"{index}η")
            row["history"] = ", ".join(offsets) if offsets else "Εκτός 20άδας"
            rows.append(row)
        return pd.DataFrame(rows)

    def get_last_three_draws_analysis(self, df, number_cols):
        if df is None or df.empty:
            return "Δεν υπάρχουν κληρώσεις στη βάση."
        
        lines = ["### 📋 Ανάλυση 3 Τελευταίων Κληρώσεων (Προηγούμενη Εμφάνιση Αριθμών)", ""]
        
        # Παίρνουμε τις 3 πρώτες γραμμές (index 0, 1, 2)
        top_three = df.head(3)
        
        for target_idx, (_, target_row) in enumerate(top_three.iterrows()):
            did = int(target_row["draw_id"])
            ddate = target_row["draw_date"]
            nums = [int(target_row[c]) for c in number_cols if pd.notna(target_row[c])]
            extra = f" + Extra: {int(target_row['extra'])}" if pd.notna(target_row.get("extra")) else ""
            
            lines.append(f"**Κλήρωση ID: {did}** ({ddate}) | Αριθμοί: `{nums}`{extra}")
            lines.append("   * **Πότε είχε εμφανιστεί ο κάθε αριθμός (πριν από αυτή την κλήρωση):**")
            
            # Το ιστορικό που προηγείται ΑΥΤΗΣ της κλήρωσης είναι ό,τι βρίσκεται κάτω από το target_idx
            historical_df = df.iloc[target_idx + 1:]
            
            for num in nums:
                last_seen_str = "Δεν βρέθηκε στο διαθέσιμο ιστορικό"
                if not historical_df.empty:
                    for h_idx, (_, h_row) in enumerate(historical_df.iterrows(), start=1):
                        h_nums = [int(h_row[c]) for c in number_cols if pd.notna(h_row[c])]
                        if num in h_nums:
                            last_seen_str = f"{h_idx} κληρώσεις πριν"
                            break
                lines.append(f"     - Αριθμός **{num}**: {last_seen_str}")
            lines.append("")
            
        return "\n".join(lines)


class LotteryDBEvaluator:
    def __init__(self, db_path=DB_PATH, game_type="joker"):
        self.db_path = db_path
        self.game_type = game_type
        self.weights = {5: {0: .556, 1: .348, 2: .084, 3: .012}, 10: {0: .307, 1: .385, 2: .217, 3: .091}, 15: {0: .169, 1: .321, 2: .283, 3: .227}, 20: {0: .096, 1: .231, 2: .281, 3: .393}}
        self.window_weights = {5: .15, 10: .25, 15: .30, 20: .30}

    def fetch_recent_draws(self, limit=20):
        with sqlite3.connect(self.db_path) as conn:
            return pd.read_sql_query(
                "SELECT num1,num2,num3,num4,num5 FROM draws WHERE game_type=? ORDER BY draw_date DESC,draw_id DESC LIMIT ?",
                conn, params=(self.game_type, limit))

    def evaluate_combination(self, combination):
        recent = self.fetch_recent_draws()
        if recent.empty:
            return None, "Δεν βρέθηκαν δεδομένα στη βάση."
        result = {}
        for num in combination:
            score = 0
            for window, weight in self.window_weights.items():
                hits = sum(num in row.dropna().astype(int).tolist() for _, row in recent.head(window).iterrows())
                score += self.weights[window].get(min(hits, 3), 0) * weight
            result[num] = score
        return round(sum(result.values()) / len(combination), 4), result


st.set_page_config(page_title="Lottery Unified Analyzer", page_icon="🎰", layout="wide")
if "analyzer" not in st.session_state:
    st.session_state.analyzer = LotteryFrequencyAnalyzer(DB_PATH)
if "evaluator" not in st.session_state:
    st.session_state.evaluator = LotteryDBEvaluator(DB_PATH)
if "last_sync_time" not in st.session_state:
    st.session_state.last_sync_time = "Δεν έχει γίνει συγχρονισμός"

st.title("🎰 Lottery Frequency Analyzer & Probability Estimator")
game_choice = st.sidebar.selectbox("Επιλογή Παιχνιδιού:", ["joker", "lotto"], format_func=lambda x: "Τζόκερ (1-45)" if x == "joker" else "Λόττο (1-49)")
st.session_state.evaluator.game_type = game_choice

auto_key = f"auto_sync_{game_choice}"
last_auto = st.session_state.get(auto_key)
if last_auto is None or (datetime.now() - last_auto).total_seconds() >= AUTO_SYNC_MINUTES * 60:
    ok, msg, sync_time = st.session_state.analyzer.sync_opap_data(game_choice)
    st.session_state[auto_key] = datetime.now()
    if sync_time:
        st.session_state.last_sync_time = sync_time
    if not ok:
        st.sidebar.warning(msg)

if st.sidebar.button("🔄 Χειροκίνητη ενημέρωση από ΟΠΑΠ"):
    with st.spinner("Λήψη νέων κληρώσεων από τον ΟΠΑΠ..."):
        ok, msg, sync_time = st.session_state.analyzer.sync_opap_data(game_choice)
    st.session_state.last_sync_time = sync_time or st.session_state.last_sync_time
    st.sidebar.success(msg) if ok else st.sidebar.error(msg)
    st.rerun()

if st.sidebar.button("🗑️ Καθαρισμός & νέα λήψη"):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM draws WHERE game_type = ?", (game_choice,))
    ok, msg, sync_time = st.session_state.analyzer.sync_opap_data(game_choice)
    st.session_state.last_sync_time = sync_time or st.session_state.last_sync_time
    st.sidebar.success(msg) if ok else st.sidebar.error(msg)
    st.rerun()

st.sidebar.info(f"**Τελευταίος συγχρονισμός:**\n{st.session_state.last_sync_time}\n\nΑυτόματος έλεγχος κάθε {AUTO_SYNC_MINUTES} λεπτά.")

tab1, tab2 = st.tabs(["📊 Ανάλυση Συχνότητας & Πρόσφατες Κληρώσεις", "🎯 Εκτίμηση Συνδυασμών"])
with tab1:
    st.subheader(f"Ανάλυση & 3 Τελευταίες Κληρώσεις ({'Τζόκερ' if game_choice == 'joker' else 'Λόττο'})")
    
    df_draws = st.session_state.analyzer.load_draws(game_choice)
    if not df_draws.empty:
        # Εμφάνιση αναλυτικά των 3 τελευταίων κληρώσεων και πότε είχε ξαναεμφανιστεί κάθε αριθμός τους
        st.markdown(st.session_state.analyzer.get_last_three_draws_analysis(df_draws, ["num1", "num2", "num3", "num4", "num5"]))
        st.divider()

    f5 = st.text_input("Φίλτρο εμφανίσεων στις 5 τελευταίες:")
    f20 = st.text_input("Φίλτρο εμφανίσεων στις 20 τελευταίες:")
    
    if df_draws.empty:
        st.warning("Δεν βρέθηκαν δεδομένα στη βάση. Πατήστε χειροκίνητη ενημέρωση.")
    else:
        cols = ["num1", "num2", "num3", "num4", "num5"]
        stats = st.session_state.analyzer.get_appearance_counts(df_draws, cols)
        if f5.strip().isdigit(): stats = stats[stats.freq_5 == int(f5)]
        if f20.strip().isdigit(): stats = stats[stats.freq_20 == int(f20)]
        
        st.dataframe(
            stats.rename(columns={
                "number": "Αριθμός",
                "freq_5": "Εμφανίσεις (5)",
                "freq_10": "Εμφανίσεις (10)",
                "freq_15": "Εμφανίσεις (15)",
                "freq_20": "Εμφανίσεις (20)",
                "history": "Ιστορικό 20 κληρώσεων"
            }), 
            use_container_width=True, 
            hide_index=True
        )

with tab2:
    max_limit = 45 if game_choice == "joker" else 49
    st.subheader("Έλεγχος & Εκτίμηση Συνδυασμού")
    if "selected_nums" not in st.session_state: st.session_state.selected_nums = [5, 12, 18, 25, 33]
    st.session_state.selected_nums = [n for n in st.session_state.selected_nums if n <= max_limit]
    selected = st.multiselect(f"Αριθμοί (1-{max_limit}):", range(1, max_limit + 1), default=st.session_state.selected_nums)
    if st.button("🎲 Τυχαία επιλογή 5"): st.session_state.selected_nums = sorted(random.sample(list(range(1, max_limit + 1)), 5)); st.rerun()
    if st.button("📊 Εκτίμηση"):
        if not selected: st.warning("Επιλέξτε τουλάχιστον έναν αριθμό.")
        elif len(selected) > 10: st.warning("Επιτρέπονται έως 10 αριθμούς.")
        else:
            score, details = st.session_state.evaluator.evaluate_combination(selected)
            if score is None: st.error(details)
            else:
                st.metric("Μέσο σκορ συνδυασμού", f"{score:.4f}")
                st.json({str(k): round(v, 4) for k, v in details.items()})
