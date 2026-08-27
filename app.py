from datetime import datetime, timedelta
import random
import sqlite3
from itertools import combinations
from pathlib import Path

import pandas as pd
import plotly.express as px
import requests
import streamlit as st

DB_PATH = str(Path(__file__).with_name("lottery.db"))
OPAP_GAME_IDS = {"joker": 5104, "lotto": 5103}
AUTO_SYNC_MINUTES = 15
EXPORT_DIR = Path(__file__).with_name("exports")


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

    def save_frequency_csv(self, dataframe, game_type, latest=False):
        """Αποθηκεύει αντίγραφο CSV στον φάκελο exports του server."""
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        suffix = "latest" if latest else datetime.now().strftime("%Y%m%d_%H%M%S")
        path = EXPORT_DIR / f"{game_type}_frequency_analysis_{suffix}.csv"
        dataframe.to_csv(path, index=False, encoding="utf-8-sig")
        return path

    def get_appearance_counts(self, df, number_cols, intervals=(5, 10, 15, 20), number_values=None, excluded_draw_ids=None):
        """Υπολογίζει εμφανίσεις ανά παράθυρο, με δυνατότητα εξαίρεσης συγκεκριμένων κληρώσεων."""
        columns = ["number"] + [f"freq_{i}" for i in intervals] + ["history"]
        if df.empty:
            return pd.DataFrame(columns=columns)

        excluded = {int(value) for value in (excluded_draw_ids or [])}
        rows = []
        if number_values is None:
            numbers = sorted({int(v) for col in number_cols for v in df[col].dropna()})
        else:
            numbers = [int(value) for value in number_values]

        def row_is_excluded(row):
            try:
                return int(row.get("draw_id")) in excluded
            except (TypeError, ValueError):
                return False

        for number in numbers:
            row = {"number": number}
            for interval in intervals:
                window = df.head(interval)
                if excluded:
                    window = window.loc[~window.apply(row_is_excluded, axis=1)]
                row[f"freq_{interval}"] = sum(
                    number in [int(r[c]) for c in number_cols if pd.notna(r[c])]
                    for _, r in window.iterrows()
                )

            offsets = []
            history_window = df.head(20)
            if excluded:
                history_window = history_window.loc[~history_window.apply(row_is_excluded, axis=1)]
            for index, (_, history_row) in enumerate(history_window.iterrows(), start=1):
                nums = [int(history_row[c]) for c in number_cols if pd.notna(history_row[c])]
                if number in nums:
                    offsets.append(f"{index}η")
            row["history"] = ", ".join(offsets) if offsets else "Εκτός 20άδας"
            rows.append(row)
        return pd.DataFrame(rows)

    @staticmethod
    def frequency_bucket(value):
        """Ομαδοποιεί τις εμφανίσεις στις κατηγορίες 0, 1, 2 και 3+."""
        value = int(value)
        return "0" if value == 0 else "1" if value == 1 else "2" if value == 2 else "3+"

    def get_frequency_buckets(self, stats, interval):
        """Επιστρέφει πλήθος και λίστα αριθμών για κάθε κατηγορία συχνότητας."""
        if stats.empty:
            return pd.DataFrame(columns=["category", "number_count", "numbers"])
        bucket_order = ["0", "1", "2", "3+"]
        bucket_column = f"freq_{interval}"
        rows = []
        for category in bucket_order:
            numbers = sorted(
                int(number)
                for number in stats.loc[stats[bucket_column].map(self.frequency_bucket) == category, "number"]
            )
            rows.append({
                "category": category,
                "number_count": len(numbers),
                "numbers": ", ".join(map(str, numbers)) if numbers else "—",
            })
        return pd.DataFrame(rows)

    def backtest_hot_cold(self, df, number_cols, max_number, lookback=20, hot_weight=1.0, overdue_weight=0.0):
        """Walk-forward backtest με βασικές και υβριδική Hot+Overdue στρατηγική."""
        if df.empty or len(df) <= lookback:
            return pd.DataFrame(), f"Χρειάζονται περισσότερες από {lookback} κληρώσεις."

        ordered = df.sort_values(["draw_date", "draw_id"], ascending=[True, True]).reset_index(drop=True)
        records = []
        for target_idx in range(lookback, len(ordered)):
            training = ordered.iloc[target_idx - lookback:target_idx]
            target = ordered.iloc[target_idx]
            target_numbers = {int(target[col]) for col in number_cols if pd.notna(target[col])}
            counts = {number: 0 for number in range(1, max_number + 1)}
            delay = {number: lookback for number in range(1, max_number + 1)}
            for train_idx, (_, row) in enumerate(training.iloc[::-1].iterrows()):
                draw_numbers = {int(row[col]) for col in number_cols if pd.notna(row[col])}
                for number in draw_numbers:
                    if number in counts:
                        counts[number] += 1
                        delay[number] = min(delay[number], train_idx)

            max_count = max(counts.values()) or 1
            max_delay = max(delay.values()) or 1
            hot_score = {n: counts[n] / max_count for n in counts}
            overdue_score = {n: delay[n] / max_delay for n in counts}
            combined_score = {
                n: hot_weight * hot_score[n] + overdue_weight * overdue_score[n]
                for n in counts
            }
            rankings = {
                "Hot": sorted(counts, key=lambda n: (-counts[n], delay[n], n)),
                "Cold": sorted(counts, key=lambda n: (counts[n], -delay[n], n)),
                "Overdue": sorted(counts, key=lambda n: (-delay[n], counts[n], n)),
                "Hot+Overdue": sorted(combined_score, key=lambda n: (-combined_score[n], n)),
            }
            for strategy, ranking in rankings.items():
                picks = set(ranking[:5])
                records.append({
                    "draw_date": target["draw_date"],
                    "strategy": strategy,
                    "hits": len(picks & target_numbers),
                    "target_numbers": ", ".join(map(str, sorted(target_numbers))),
                    "selected_numbers": ", ".join(map(str, sorted(picks))),
                })
        return pd.DataFrame(records), None

    def optimize_hot_overdue(self, df, number_cols, max_number, lookbacks=(10, 20, 50), weights=(0.25, 0.5, 0.75)):
        """Grid search με out-of-sample walk-forward μετρική τις μέσες επιτυχίες."""
        candidates = []
        for lookback in lookbacks:
            for hot_weight in weights:
                bt, error = self.backtest_hot_cold(
                    df, number_cols, max_number, lookback, hot_weight, 1.0 - hot_weight
                )
                if error:
                    continue
                hybrid = bt[bt["strategy"] == "Hot+Overdue"]
                if not hybrid.empty:
                    candidates.append({
                        "lookback": lookback,
                        "hot_weight": hot_weight,
                        "overdue_weight": round(1.0 - hot_weight, 2),
                        "tests": len(hybrid),
                        "mean_hits": hybrid["hits"].mean(),
                        "hit_rate_3_plus": (hybrid["hits"] >= 3).mean() * 100,
                    })
        result = pd.DataFrame(candidates)
        if not result.empty:
            result = result.sort_values(["mean_hits", "hit_rate_3_plus"], ascending=False).reset_index(drop=True)
        return result

    def backtest_combinations(self, df, number_cols, max_number, lookback=20, combination_size=2, top_k=10, min_support=2):
        """Walk-forward αξιολόγηση pairs/triplets χωρίς look-ahead leakage.

        Μετρά support/lift μόνο στο training window και αξιολογεί αν οι επιλεγμένοι
        συνδυασμοί εμφανίζονται στην target κλήρωση. Οι συνδυασμοί δεν παρουσιάζονται
        ως ανεξάρτητες πιθανότητες.
        """
        if combination_size not in (2, 3):
            return pd.DataFrame(), "Το μέγεθος συνδυασμού πρέπει να είναι 2 ή 3."
        if df.empty or len(df) <= lookback:
            return pd.DataFrame(), f"Χρειάζονται περισσότερες από {lookback} κληρώσεις."
        ordered = df.sort_values(["draw_date", "draw_id"], ascending=[True, True]).reset_index(drop=True)
        records = []
        for target_idx in range(lookback, len(ordered)):
            training = ordered.iloc[target_idx - lookback:target_idx]
            target = ordered.iloc[target_idx]
            target_numbers = {int(target[col]) for col in number_cols if pd.notna(target[col])}
            support = {}
            for _, row in training.iterrows():
                draw_numbers = sorted({int(row[col]) for col in number_cols if pd.notna(row[col])})
                for combo in combinations(draw_numbers, combination_size):
                    support[combo] = support.get(combo, 0) + 1
            candidates = [(combo, count) for combo, count in support.items() if count >= min_support]
            baseline = (len(target_numbers) * (len(target_numbers) - 1) / 2) if combination_size == 2 else (len(target_numbers) * (len(target_numbers) - 1) * (len(target_numbers) - 2) / 6)
            # Exact draw-level baseline: probability a random combination of size k is contained in a draw.
            from math import comb
            total_combos = comb(max_number, combination_size)
            observed_per_draw = comb(len(target_numbers), combination_size)
            expected_rate = observed_per_draw / total_combos if total_combos else 0.0
            ranked = sorted(candidates, key=lambda item: (-item[1], item[0]))[:top_k]
            selected = {combo for combo, _ in ranked}
            actual_combos = set(combinations(sorted(target_numbers), combination_size))
            hits = len(selected & actual_combos)
            records.append({
                "draw_date": target["draw_date"],
                "combination_size": combination_size,
                "combination_type": "Pair" if combination_size == 2 else "Triplet",
                "lookback": lookback,
                "top_k": top_k,
                "min_support": min_support,
                "candidate_count": len(candidates),
                "selected_count": len(selected),
                "hits": hits,
                "expected_random_rate": expected_rate,
                "selected": "; ".join("·".join(map(str, combo)) for combo in sorted(selected)),
            })
        return pd.DataFrame(records), None

    def summarize_combination_backtest(self, results):
        """Σύνοψη pair/triplet backtest με rate επιτυχημένων target combinations."""
        if results is None or results.empty:
            return pd.DataFrame()
        summary = results.groupby("combination_type").agg(
            δοκιμές=("hits", "count"),
            μέσες_επιτυχίες=("hits", "mean"),
            δοκιμές_με_τουλάχιστον_ένα=("hits", lambda values: (values >= 1).mean() * 100),
            μέγιστες_επιτυχίες=("hits", "max"),
            μέσος_αριθμός_υποψηφίων=("candidate_count", "mean"),
        ).reset_index()
        return summary.round(3)

    def get_hot_cold_stats(self, df, number_cols, max_number, window=20, excluded_draw_ids=None):
        """Υπολογίζει hot/cold και συνεχόμενες κληρώσεις από την τελευταία εμφάνιση."""
        excluded = {int(value) for value in (excluded_draw_ids or [])}
        recent = df.head(window).copy()
        if excluded and "draw_id" in recent.columns:
            recent = recent.loc[~recent["draw_id"].isin(excluded)]
        rows = []
        for number in range(1, max_number + 1):
            appearances = 0
            draws_since_last = len(recent)
            for index, (_, row) in enumerate(recent.iterrows()):
                draw_numbers = {int(row[col]) for col in number_cols if pd.notna(row[col])}
                if number in draw_numbers:
                    appearances += 1
                    if draws_since_last == len(recent):
                        draws_since_last = index
            rows.append({
                "number": number,
                "appearances": appearances,
                "draws_since_last": draws_since_last,
                "delay_is_at_least_window": draws_since_last == len(recent) and len(recent) > 0,
            })
        result = pd.DataFrame(rows)
        low = result["appearances"].quantile(0.25)
        high = result["appearances"].quantile(0.75)
        result["classification"] = "Κανονικός"
        result.loc[result["appearances"] >= high, "classification"] = "Hot"
        result.loc[result["appearances"] <= low, "classification"] = "Cold"
        return result.sort_values(
            ["appearances", "draws_since_last", "number"], ascending=[False, False, True]
        )

    def get_frequency_timeline(self, df, number_cols, selected_numbers):
        """Δημιουργεί σωρευτικές εμφανίσεις ανά κλήρωση για το χρονικό γράφημα."""
        if df.empty or not selected_numbers:
            return pd.DataFrame(columns=["draw_date", "number", "cumulative_appearances"])

        timeline = []
        cumulative = {int(number): 0 for number in selected_numbers}
        ordered = df.sort_values(["draw_date", "draw_id"], ascending=[True, True])
        for _, row in ordered.iterrows():
            draw_numbers = {
                int(row[col]) for col in number_cols if pd.notna(row[col])
            }
            for number in cumulative:
                cumulative[number] += int(number in draw_numbers)
                timeline.append({
                    "draw_date": pd.to_datetime(row["draw_date"]),
                    "number": str(number),
                    "cumulative_appearances": cumulative[number],
                })
        return pd.DataFrame(timeline)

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

    def get_frequency_profile(self, max_number, period="all", excluded_draw_ids=None):
        """Επιστρέφει εμφανίσεις ανά αριθμό και μέση συχνότητα, με προαιρετικές εξαιρέσεις."""
        query = (
            "SELECT draw_id,num1,num2,num3,num4,num5 FROM draws WHERE game_type=? "
            "AND draw_date >= ? ORDER BY draw_date DESC,draw_id DESC"
        )
        params = [self.game_type]
        if period == "year":
            params.append((datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d %H:%M:%S"))
        else:
            query = query.replace(" AND draw_date >= ?", "")

        with sqlite3.connect(self.db_path) as conn:
            draws = pd.read_sql_query(query, conn, params=params)

        excluded = {int(value) for value in (excluded_draw_ids or [])}
        if excluded and not draws.empty:
            draws = draws.loc[~draws["draw_id"].isin(excluded)]

        counts = {number: 0 for number in range(1, max_number + 1)}
        number_cols = ["num1", "num2", "num3", "num4", "num5"]
        for _, row in draws.iterrows():
            for col in number_cols:
                if pd.notna(row[col]):
                    number = int(row[col])
                    if 1 <= number <= max_number:
                        counts[number] += 1

        average = sum(counts.values()) / max_number if max_number else 0
        return counts, average, len(draws)

    def evaluate_combination(self, combination, max_number, frequency_period="all"):
        recent = self.fetch_recent_draws()
        if recent.empty:
            return None, "Δεν βρέθηκαν δεδομένα στη βάση."

        frequencies, average_frequency, draw_count = self.get_frequency_profile(
            max_number, frequency_period
        )
        if average_frequency <= 0:
            return None, "Δεν βρέθηκαν εμφανίσεις για τον υπολογισμό της συχνότητας."

        result = {}
        for num in combination:
            base_score = 0
            for window, weight in self.window_weights.items():
                hits = sum(
                    num in row.dropna().astype(int).tolist()
                    for _, row in recent.head(window).iterrows()
                )
                base_score += self.weights[window].get(min(hits, 3), 0) * weight

            # Σχετική συχνότητα: 1.00 σημαίνει ακριβώς τη μέση συχνότητα.
            # Τα όρια αποτρέπουν μηδενισμό ή υπερβολική επίδραση ενός μικρού δείγματος.
            frequency_multiplier = max(
                0.25, min(1.75, frequencies[num] / average_frequency)
            )
            adjusted_score = base_score * frequency_multiplier
            result[num] = {
                "base_score": round(base_score, 4),
                "appearances": frequencies[num],
                "average_appearances": round(average_frequency, 2),
                "frequency_multiplier": round(frequency_multiplier, 4),
                "adjusted_score": round(adjusted_score, 4),
                "draws_in_period": draw_count,
            }

        final_score = sum(item["adjusted_score"] for item in result.values()) / len(combination)
        return round(final_score, 4), result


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

tab1, tab2, tab3 = st.tabs(["📊 Ανάλυση Συχνότητας & Πρόσφατες Κληρώσεις", "🎯 Εκτίμηση Συνδυασμών", "🧪 Backtesting"])
with tab1:
    st.subheader(f"Ανάλυση & 3 Τελευταίες Κληρώσεις ({'Τζόκερ' if game_choice == 'joker' else 'Λόττο'})")
    
    df_draws = st.session_state.analyzer.load_draws(game_choice)
    if not df_draws.empty:
        # Εμφάνιση αναλυτικά των 3 τελευταίων κληρώσεων και πότε είχε ξαναεμφανιστεί κάθε αριθμός τους
        st.markdown(st.session_state.analyzer.get_last_three_draws_analysis(df_draws, ["num1", "num2", "num3", "num4", "num5"]))
        st.divider()

    recent_draw_labels = {}
    for position, (_, draw_row) in enumerate(df_draws.head(10).iterrows(), start=1):
        draw_id = int(draw_row["draw_id"])
        recent_draw_labels[draw_id] = f"{position}η από τις τελευταίες 10 · ID {draw_id} · {draw_row['draw_date']}"
    excluded_draw_ids = st.multiselect(
        "Εξαίρεση κληρώσεων από την καταμέτρηση:",
        options=list(recent_draw_labels),
        format_func=lambda draw_id: recent_draw_labels[draw_id],
        key=f"excluded_frequency_draws_{game_choice}",
        help="Οι επιλεγμένες κληρώσεις εξαιρούνται από τα παράθυρα 5, 10, 15 και 20 και από τις κατηγορίες προτεινόμενων αριθμών.",
    )
    if excluded_draw_ids:
        st.info("Εξαιρέθηκαν: " + ", ".join(recent_draw_labels[draw_id] for draw_id in excluded_draw_ids))

    max_number_for_game = 45 if game_choice == "joker" else 49
    tens_options = {"Όλες οι δεκάδες": None}
    for start in range(1, max_number_for_game + 1, 10):
        end = min(start + 9, max_number_for_game)
        tens_options[f"{start}–{end}"] = (start, end)
    selected_tens_label = st.selectbox(
        "Φίλτρο δεκάδας αριθμών:",
        list(tens_options),
        key=f"frequency_tens_group_{game_choice}",
        help="Περιορίζει το διάγραμμα, τις κατηγορίες και τον πίνακα στη δεκάδα που επέλεξες.",
    )
    selected_tens = tens_options[selected_tens_label]

    f5 = st.text_input("Φίλτρο εμφανίσεων στις 5 τελευταίες:")
    f20 = st.text_input("Φίλτρο εμφανίσεων στις 20 τελευταίες:")
    frequency_analysis_period = st.selectbox(
        "Περίοδος πολλαπλασιαστή συχνότητας:",
        ["all", "year"],
        format_func=lambda value: "Όλο το διαθέσιμο ιστορικό" if value == "all" else "Τελευταίο έτος",
        key="frequency_analysis_period",
    )
    chart_window = st.selectbox(
        "Παράθυρο διαγράμματος:",
        [5, 10, 15, 20],
        index=1,
        format_func=lambda value: f"Τελευταίες {value} κληρώσεις",
        key="frequency_chart_window",
        help="Η προεπιλογή είναι οι τελευταίες 10 κληρώσεις για πιο σταθερή εικόνα. Μπορείς να επιλέξεις και 5, 15 ή 20.",
    )
    only_above_one = st.checkbox(
        "Εμφάνιση μόνο αριθμών με πολλαπλασιαστή > 1,0",
        key="only_frequency_multiplier_above_one",
    )
    
    if df_draws.empty:
        st.warning("Δεν βρέθηκαν δεδομένα στη βάση. Πατήστε χειροκίνητη ενημέρωση.")
    else:
        cols = ["num1", "num2", "num3", "num4", "num5"]
        max_limit = max_number_for_game
        stats = st.session_state.analyzer.get_appearance_counts(
            df_draws,
            cols,
            intervals=(5, 10, 15, 20),
            number_values=range(1, max_limit + 1),
            excluded_draw_ids=excluded_draw_ids,
        )
        counts, average_frequency, _ = st.session_state.evaluator.get_frequency_profile(
            max_limit, frequency_analysis_period, excluded_draw_ids=excluded_draw_ids
        )
        stats["frequency_multiplier"] = stats["number"].map(
            lambda number: max(0.25, min(1.75, counts.get(int(number), 0) / average_frequency))
            if average_frequency > 0 else 1.0
        ).round(4)
        stats["category_5"] = stats["freq_5"].map(st.session_state.analyzer.frequency_bucket)
        stats["category_10"] = stats["freq_10"].map(st.session_state.analyzer.frequency_bucket)
        if selected_tens:
            tens_min, tens_max = selected_tens
            stats = stats.loc[stats["number"].between(tens_min, tens_max)]
        if f5.strip().isdigit(): stats = stats[stats.freq_5 == int(f5)]
        if f20.strip().isdigit(): stats = stats[stats.freq_20 == int(f20)]
        if only_above_one: stats = stats[stats.frequency_multiplier > 1.0]

        st.subheader("Διάγραμμα συχνότητας εμφάνισης αριθμών")
        chart_data = stats.sort_values(f"freq_{chart_window}")
        if chart_data.empty:
            st.info("Δεν υπάρχουν αριθμοί που να ικανοποιούν τα επιλεγμένα φίλτρα.")
        else:
            frequency_column = f"freq_{chart_window}"
            chart_data = chart_data.copy()
            chart_data["frequency_label"] = chart_data[frequency_column].map(
                lambda value: f"{int(value)}" if int(value) > 0 else "0"
            )
            fig = px.bar(
                chart_data,
                x="number",
                y=frequency_column,
                color="frequency_multiplier",
                text="frequency_label",
                color_continuous_scale="RdYlGn",
                labels={
                    "number": "Αριθμός",
                    frequency_column: "Εμφανίσεις",
                    "frequency_multiplier": "Πολλαπλασιαστής",
                },
                title=f"Συχνότητα στις τελευταίες {chart_window} κληρώσεις",
            )
            fig.update_traces(
                textposition="outside",
                textfont=dict(size=10, color="#333333"),
                cliponaxis=False,
                hovertemplate="Αριθμός %{x}<br>Εμφανίσεις: %{y}<extra></extra>",
            )
            max_frequency = int(chart_data[frequency_column].max()) if not chart_data.empty else 0
            fig.update_layout(
                xaxis=dict(dtick=1),
                yaxis=dict(rangemode="tozero", range=[0, max(1, max_frequency + 1)]),
                coloraxis_colorbar_title="Πολλαπλασιαστής",
                margin=dict(t=80, b=70),
            )
            st.plotly_chart(fig, use_container_width=True)
            zero_numbers = chart_data.loc[chart_data[frequency_column] == 0, "number"].astype(int).tolist()
            if zero_numbers:
                st.info(
                    f"Δεν εμφανίστηκαν στις τελευταίες {chart_window} κληρώσεις "
                    f"({len(zero_numbers)} αριθμοί): "
                    + ", ".join(map(str, zero_numbers))
                )
            else:
                st.success(f"Όλοι οι αριθμοί εμφανίστηκαν τουλάχιστον μία φορά στις τελευταίες {chart_window} κληρώσεις.")

        st.subheader("Κατηγορίες αριθμών ανά συχνότητα")
        st.caption("Οι κατηγορίες υπολογίζονται μετά την αφαίρεση των επιλεγμένων κληρώσεων. Το 3+ σημαίνει τρεις ή περισσότερες εμφανίσεις στο αντίστοιχο παράθυρο.")
        bucket_frames = {
            5: st.session_state.analyzer.get_frequency_buckets(stats, 5),
            10: st.session_state.analyzer.get_frequency_buckets(stats, 10),
        }
        bucket_cols = st.columns(2)
        bucket_colors = {"0": "#4d78a6", "1": "#c18b3b", "2": "#d86a4a", "3+": "#1f766b"}
        for column, interval in zip(bucket_cols, (5, 10)):
            with column:
                bucket_df = bucket_frames[interval]
                bucket_fig = px.bar(
                    bucket_df,
                    x="category",
                    y="number_count",
                    color="category",
                    text="number_count",
                    category_orders={"category": ["0", "1", "2", "3+"]},
                    color_discrete_map=bucket_colors,
                    labels={"category": "Εμφανίσεις", "number_count": "Πλήθος αριθμών"},
                    title=f"Τελευταίες {interval} κληρώσεις",
                )
                bucket_fig.update_layout(showlegend=False, yaxis=dict(dtick=1), margin=dict(t=55, r=10, l=10, b=10))
                st.plotly_chart(bucket_fig, use_container_width=True)
                st.dataframe(
                    bucket_df.rename(columns={"category": "Κατηγορία εμφανίσεων", "number_count": "Πλήθος αριθμών", "numbers": "Αριθμοί"}),
                    use_container_width=True,
                    hide_index=True,
                )

        display_stats = stats.rename(columns={
            "number": "Αριθμός",
            "freq_5": "Εμφανίσεις (5)",
            "freq_10": "Εμφανίσεις (10)",
            "freq_15": "Εμφανίσεις (15)",
            "freq_20": "Εμφανίσεις (20)",
            "category_5": "Κατηγορία (5)",
            "category_10": "Κατηγορία (10)",
            "frequency_multiplier": "Πολλαπλασιαστής συχνότητας",
            "history": "Ιστορικό 20 κληρώσεων",
        })
        csv_data = display_stats.to_csv(index=False).encode("utf-8-sig")
        if st.download_button(
            "⬇️ Εξαγωγή αποτελεσμάτων σε CSV",
            data=csv_data,
            file_name=f"{game_choice}_frequency_analysis.csv",
            mime="text/csv",
            help="Κατεβάζει τον πίνακα όπως εμφανίζεται μετά τα ενεργά φίλτρα και αποθηκεύει αντίγραφο στον server.",
        ):
            saved_path = st.session_state.analyzer.save_frequency_csv(
                display_stats, game_choice, latest=False
            )
            st.success(f"Αποθηκεύτηκε και στον server: `{saved_path}`")
        st.session_state.analyzer.save_frequency_csv(display_stats, game_choice, latest=True)
        st.caption(f"Αυτόματο αντίγραφο server: `{EXPORT_DIR / f'{game_choice}_frequency_analysis_latest.csv'}`")
        st.dataframe(display_stats, use_container_width=True, hide_index=True)

        st.subheader("Χρονική εξέλιξη σωρευτικών εμφανίσεων")
        timeline_numbers = st.multiselect(
            "Αριθμοί στο χρονικό γράφημα:",
            options=list(range(1, max_limit + 1)),
            default=list(range(1, min(max_limit, 5) + 1)),
            key="timeline_numbers",
            help="Επίλεξε έναν ή περισσότερους αριθμούς. Το γράφημα δείχνει πόσες φορές έχουν εμφανιστεί σωρευτικά μέχρι κάθε κλήρωση.",
        )
        timeline = st.session_state.analyzer.get_frequency_timeline(
            df_draws, cols, timeline_numbers
        )
        if timeline.empty:
            st.info("Επίλεξε τουλάχιστον έναν αριθμό για να εμφανιστεί το γράφημα.")
        else:
            timeline_fig = px.line(
                timeline,
                x="draw_date",
                y="cumulative_appearances",
                color="number",
                markers=True,
                labels={
                    "draw_date": "Ημερομηνία κλήρωσης",
                    "cumulative_appearances": "Σωρευτικές εμφανίσεις",
                    "number": "Αριθμός",
                },
                title="Σωρευτικές εμφανίσεις ανά κλήρωση",
            )
            timeline_fig.update_layout(hovermode="x unified")
            st.plotly_chart(timeline_fig, use_container_width=True)

        st.subheader("Hot / Cold και καθυστερημένοι αριθμοί")
        hot_cold_window = st.selectbox(
            "Παράθυρο hot/cold:",
            [20, 50, 100],
            format_func=lambda value: f"Τελευταίες {value} κληρώσεις",
            key="hot_cold_window",
        )
        hot_cold = st.session_state.analyzer.get_hot_cold_stats(
            df_draws, cols, max_limit, hot_cold_window, excluded_draw_ids=excluded_draw_ids
        )
        hot_cold_fig = px.bar(
            hot_cold.sort_values(["appearances", "number"]),
            x="appearances",
            y="number",
            color="classification",
            orientation="h",
            color_discrete_map={"Hot": "#d62728", "Cold": "#1f77b4", "Κανονικός": "#7f7f7f"},
            hover_data={"draws_since_last": True, "appearances": True, "number": True},
            labels={
                "appearances": "Εμφανίσεις στο παράθυρο",
                "number": "Αριθμός",
                "classification": "Κατηγορία",
                "draws_since_last": "Κληρώσεις από τελευταία εμφάνιση",
            },
            title="Ενδεικτική κατάταξη hot/cold και καθυστερημένων αριθμών",
        )
        st.plotly_chart(hot_cold_fig, use_container_width=True)
        delayed_numbers = hot_cold.loc[hot_cold["draws_since_last"] > 10, "number"].astype(int).tolist()
        if delayed_numbers:
            st.warning(
                f"Προειδοποίηση ιστορικής καθυστέρησης: {len(delayed_numbers)} αριθμοί δεν εμφανίστηκαν "
                f"σε περισσότερες από 10 συνεχόμενες κληρώσεις στο επιλεγμένο παράθυρο: "
                + ", ".join(map(str, delayed_numbers))
            )
            st.dataframe(
                hot_cold.loc[hot_cold["draws_since_last"] > 10, ["number", "draws_since_last", "appearances"]]
                .rename(columns={
                    "number": "Αριθμός",
                    "draws_since_last": "Κληρώσεις από τελευταία εμφάνιση",
                    "appearances": "Εμφανίσεις στο παράθυρο",
                }),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.success("Δεν βρέθηκε αριθμός με καθυστέρηση μεγαλύτερη από 10 συνεχόμενες κληρώσεις στο επιλεγμένο παράθυρο.")
        st.caption("Η ειδοποίηση είναι περιγραφικό ιστορικό σήμα, όχι πραγματική πρόβλεψη ή αύξηση της πιθανότητας στην επόμενη κλήρωση.")

with tab2:
    max_limit = 45 if game_choice == "joker" else 49
    st.subheader("Έλεγχος & Εκτίμηση Συνδυασμού")
    if "selected_nums" not in st.session_state: st.session_state.selected_nums = [5, 12, 18, 25, 33]
    st.session_state.selected_nums = [n for n in st.session_state.selected_nums if n <= max_limit]
    selected = st.multiselect(f"Αριθμοί (1-{max_limit}):", range(1, max_limit + 1), default=st.session_state.selected_nums)
    frequency_period_label = st.selectbox(
        "Περίοδος υπολογισμού συχνότητας:",
        ["all", "year"],
        format_func=lambda value: "Όλο το διαθέσιμο ιστορικό" if value == "all" else "Τελευταίο έτος",
    )
    frequency_period = frequency_period_label
    st.caption("Πολλαπλασιαστής 1,00 = μέση συχνότητα. Ο πολλαπλασιαστής περιορίζεται στο 0,25–1,75 ώστε η συχνότητα να μην κυριαρχεί στο σκορ.")
    if st.button("🎲 Τυχαία επιλογή 5"): st.session_state.selected_nums = sorted(random.sample(list(range(1, max_limit + 1)), 5)); st.rerun()
    if st.button("📊 Εκτίμηση"):
        if not selected: st.warning("Επιλέξτε τουλάχιστον έναν αριθμό.")
        elif len(selected) > 10: st.warning("Επιτρέπονται έως 10 αριθμούς.")
        else:
            score, details = st.session_state.evaluator.evaluate_combination(
                selected, max_number=max_limit, frequency_period=frequency_period
            )
            if score is None: st.error(details)
            else:
                st.metric("Μέσο προσαρμοσμένο σκορ συνδυασμού", f"{score:.4f}")
                st.dataframe(
                    pd.DataFrame(details).T.rename_axis("Αριθμός").reset_index(),
                    use_container_width=True,
                    hide_index=True,
                )

with tab3:
    max_limit = 45 if game_choice == "joker" else 49
    st.subheader("Backtesting hot/cold στρατηγικών")
    st.caption("Walk-forward έλεγχος: για κάθε παλαιότερη κλήρωση η στρατηγική χρησιμοποιεί μόνο το προηγούμενο ιστορικό. Τα αποτελέσματα είναι αξιολόγηση ιστορικού και όχι εγγύηση μελλοντικής απόδοσης.")
    backtest_window = st.selectbox(
        "Ιστορικό εκπαίδευσης ανά δοκιμή:",
        [10, 20, 50, 100],
        format_func=lambda value: f"Προηγούμενες {value} κληρώσεις",
        key="backtest_window",
    )
    if st.button("▶️ Εκτέλεση backtest", key="run_backtest"):
        bt_df = st.session_state.analyzer.load_draws(game_choice)
        bt_results, bt_error = st.session_state.analyzer.backtest_hot_cold(
            bt_df, ["num1", "num2", "num3", "num4", "num5"], max_limit, backtest_window
        )
        if bt_error:
            st.warning(bt_error)
        else:
            st.session_state.backtest_results = bt_results
            st.session_state.backtest_game = game_choice
            st.session_state.backtest_window_used = backtest_window

    if st.session_state.get("backtest_results") is not None and st.session_state.get("backtest_game") == game_choice:
        bt_results = st.session_state.backtest_results
        summary = bt_results.groupby("strategy").agg(
            δοκιμές=("hits", "count"),
            μέσες_επιτυχίες=("hits", "mean"),
            τουλάχιστον_3=("hits", lambda values: (values >= 3).mean() * 100),
            μέγιστες_επιτυχίες=("hits", "max"),
        ).reset_index()
        summary["μέσες_επιτυχίες"] = summary["μέσες_επιτυχίες"].round(3)
        summary["τουλάχιστον_3"] = summary["τουλάχιστον_3"].round(2)
        st.dataframe(summary, use_container_width=True, hide_index=True)
        fig_bt = px.bar(
            summary,
            x="strategy",
            y="μέσες_επιτυχίες",
            color="strategy",
            color_discrete_map={"Hot": "#d62728", "Cold": "#1f77b4", "Overdue": "#ff7f0e", "Hot+Overdue": "#2ca02c"},
            labels={"strategy": "Στρατηγική", "μέσες_επιτυχίες": "Μέσες σωστές επιλογές / 5"},
            title=f"Μέση επίδοση σε {st.session_state.backtest_window_used} προηγούμενες κληρώσεις ανά δοκιμή",
        )
        st.plotly_chart(fig_bt, use_container_width=True)
        fig_dist = px.box(
            bt_results,
            x="strategy",
            y="hits",
            color="strategy",
            points="all",
            color_discrete_map={"Hot": "#d62728", "Cold": "#1f77b4", "Overdue": "#ff7f0e", "Hot+Overdue": "#2ca02c"},
            labels={"strategy": "Στρατηγική", "hits": "Σωστές επιλογές / 5"},
            title="Κατανομή ιστορικών επιτυχιών ανά στρατηγική",
        )
        st.plotly_chart(fig_dist, use_container_width=True)
        if st.button("⚙️ Βελτιστοποίηση βαρών Hot+Overdue", key="optimize_backtest"):
            bt_df = st.session_state.analyzer.load_draws(game_choice)
            optimized = st.session_state.analyzer.optimize_hot_overdue(
                bt_df, ["num1", "num2", "num3", "num4", "num5"], max_limit
            )
            if optimized.empty:
                st.warning("Δεν υπάρχουν αρκετές κληρώσεις για βελτιστοποίηση.")
            else:
                st.session_state.optimized_backtest = optimized
        if st.session_state.get("optimized_backtest") is not None:
            st.subheader("Προτεινόμενες παράμετροι από το ιστορικό")
            st.dataframe(st.session_state.optimized_backtest, use_container_width=True, hide_index=True)
            st.caption("Η επιλογή γίνεται με βάση τις μέσες σωστές επιλογές στο ίδιο ιστορικό. Για αποφυγή overfitting, επιβεβαίωσε τις παραμέτρους σε νεότερο out-of-sample διάστημα.")
        bt_csv = summary.to_csv(index=False).encode("utf-8-sig")
        st.download_button("⬇️ Εξαγωγή σύνοψης backtest CSV", bt_csv, "hot_cold_backtest.csv", "text/csv", key="download_backtest")

        st.divider()
        st.subheader("Backtesting pairs / triplets")
        st.caption("Οι συνδυασμοί αξιολογούνται ως joint historical events. Τα support, lift και hit metrics δεν αποτελούν πρόβλεψη της επόμενης κλήρωσης.")
        combo_size = st.radio("Μέγεθος συνδυασμού:", [2, 3], format_func=lambda value: "Pairs (2)" if value == 2 else "Triplets (3)", horizontal=True, key="combo_size")
        combo_cols = st.columns(3)
        with combo_cols[0]: combo_top_k = st.number_input("Top K συνδυασμοί", min_value=1, max_value=50, value=10, step=1, key="combo_top_k")
        with combo_cols[1]: combo_min_support = st.number_input("Ελάχιστο support", min_value=1, max_value=20, value=2, step=1, key="combo_min_support")
        with combo_cols[2]: st.metric("Baseline", "Joint event", help="Η σωστή σύγκριση είναι με το αναμενόμενο joint-event rate, όχι με τη συχνότητα ενός μεμονωμένου αριθμού.")
        if st.button("▶️ Εκτέλεση pair/triplet backtest", key="run_combo_backtest"):
            combo_df = st.session_state.analyzer.load_draws(game_choice)
            combo_results, combo_error = st.session_state.analyzer.backtest_combinations(
                combo_df, ["num1", "num2", "num3", "num4", "num5"], max_limit,
                backtest_window, combo_size, combo_top_k, combo_min_support
            )
            if combo_error:
                st.warning(combo_error)
            else:
                st.session_state.combo_results = combo_results
                st.session_state.combo_game = game_choice
        if st.session_state.get("combo_results") is not None and st.session_state.get("combo_game") == game_choice:
            combo_results = st.session_state.combo_results
            combo_summary = st.session_state.analyzer.summarize_combination_backtest(combo_results)
            st.dataframe(combo_summary, use_container_width=True, hide_index=True)
            if not combo_results.empty:
                combo_chart = px.line(combo_results, x="draw_date", y="hits", markers=True, title="Hits επιλεγμένων combinations ανά target draw", labels={"draw_date": "Ημερομηνία", "hits": "Joint combination hits"})
                st.plotly_chart(combo_chart, use_container_width=True)
                st.download_button("⬇️ Εξαγωγή pair/triplet backtest CSV", combo_results.to_csv(index=False).encode("utf-8-sig"), "combination_backtest.csv", "text/csv", key="download_combo_backtest")
