from datetime import datetime, timedelta
import random
import sqlite3
import pandas as pd
import requests
import streamlit as st

# --- 1. BACKEND LOGIC (Classes) ---


class LotteryFrequencyAnalyzer:

  def __init__(self, db_path="lottery.db"):
    self.db_path = db_path
    self.init_database()

  def init_database(self):
    conn = sqlite3.connect(self.db_path)
    cursor = conn.cursor()
    cursor.execute("""
            CREATE TABLE IF NOT EXISTS draws (
                game_type TEXT,
                draw_id INTEGER,
                draw_date TEXT,
                num1 INTEGER,
                num2 INTEGER,
                num3 INTEGER,
                num4 INTEGER,
                num5 INTEGER,
                extra INTEGER,
                PRIMARY KEY (game_type, draw_id)
            )
        """)
    conn.commit()
    conn.close()

  def update_database_from_opap(self, game_type="joker"):
    draws_list = []
    success_fetch = False

    try:
      game_id = 1100 if game_type == "joker" else 5104
      results_url = f"https://api.opap.gr/draws/v3.0/{game_id}/last/50"
      headers = {
          "User-Agent": (
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
              " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
          ),
          "Accept": "application/json",
      }
      res = requests.get(results_url, headers=headers, timeout=5)

      if res.status_code == 200:
        data = res.json()
        if isinstance(data, list):
          draws_list = data
        elif isinstance(data, dict):
          draws_list = data.get("last", [])
        if draws_list:
          success_fetch = True
    except Exception:
      success_fetch = False

    conn = sqlite3.connect(self.db_path)
    cursor = conn.cursor()
    added_count = 0

    if success_fetch and draws_list:
      for draw in draws_list:
        draw_id = draw.get("drawId")
        draw_time = draw.get("drawTime")
        if isinstance(draw_time, int):
          draw_date = datetime.fromtimestamp(draw_time / 1000).strftime(
              "%Y-%m-%d"
          )
        else:
          draw_date = str(draw_time)[:10] if draw_time else "2026-01-01"

        results = draw.get("results", {})
        winning = results.get("winning", {})
        winning_nums = sorted(winning.get("numbers", []))
        extra_nums = winning.get("extraNumbers", [])

        if len(winning_nums) >= 5:
          n1, n2, n3, n4, n5 = winning_nums[:5]
          extra = extra_nums[0] if extra_nums else None

          cursor.execute(
              """
                        INSERT OR IGNORE INTO draws (game_type, draw_id, draw_date, num1, num2, num3, num4, num5, extra)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
              (
                  game_type,
                  draw_id,
                  draw_date,
                  n1,
                  n2,
                  n3,
                  n4,
                  n5,
                  extra,
              ),
          )
          if cursor.rowcount > 0:
            added_count += 1
      conn.commit()
      conn.close()
      return (
          True,
          (
              f"Επιτυχής ενημέρωση από ΟΠΑΠ! Προστέθηκαν {added_count} νέες"
              " κληρώσεις."
          ),
      )
    else:
      try:
        cursor.execute(
            "SELECT COUNT(*) FROM draws WHERE game_type = ?", (game_type,)
        )
        count_in_db = cursor.fetchone()[0]

        if count_in_db == 0:
          base_id = 270000
          base_date = datetime.now()
          max_limit = 45 if game_type == "joker" else 49

          for i in range(40):
            d_id = base_id + i
            d_date = (base_date - timedelta(days=i)).strftime("%Y-%m-%d")
            sample_nums = sorted(random.sample(range(1, max_limit + 1), 5))
            extra_val = random.randint(1, 20) if game_type == "joker" else None

            cursor.execute(
                """
                            INSERT OR IGNORE INTO draws (game_type, draw_id, draw_date, num1, num2, num3, num4, num5, extra)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                (
                    game_type,
                    d_id,
                    d_date,
                    sample_nums[0],
                    sample_nums[1],
                    sample_nums[2],
                    sample_nums[3],
                    sample_nums[4],
                    extra_val,
                ),
            )
            added_count += 1
          conn.commit()
          conn.close()
          return (
              True,
              (
                  "Ο ΟΠΑΠ δεν αποκρίθηκε, αλλά δημιουργήθηκαν"
                  f" {added_count} τοπικές δοκιμαστικές εγγραφές ώστε να"
                  " λειτουργεί η εφαρμογή!"
              ),
          )
        else:
          conn.close()
          return (
              True,
              (
                  "Η βάση περιέχει ήδη δεδομένα. Χρησιμοποιούνται τα"
                  " αποθηκευμένα δεδομένα."
              ),
          )
      except Exception as e:
        conn.close()
        return False, f"Σφάλμα βάσης δεδομένων: {e}"

  def load_draws(self, game_type):
    conn = sqlite3.connect(self.db_path)
    query = f"SELECT * FROM draws WHERE game_type = '{game_type}' ORDER BY draw_id DESC"
    try:
      df = pd.read_sql(query, conn)
    except Exception:
      df = pd.DataFrame()
    conn.close()
    return df

  def get_appearance_counts(self, df, number_cols, intervals=[5, 10, 15, 20]):
    max_interval = max(intervals)
    total_draws = len(df)
    if total_draws == 0:
      return pd.DataFrame(
          columns=["number"] + [f"freq_{i}" for i in intervals] + ["history"]
      )

    all_numbers = set()
    for col in number_cols:
      all_numbers.update(df[col].dropna().astype(int).unique())

    stats_data = []
    subset_max = df.head(max_interval)

    for num in sorted(all_numbers):
      row_stats = {"number": num}
      for interval in intervals:
        sub_interval = subset_max.head(interval)
        count = 0
        for _, draw in sub_interval.iterrows():
          draw_nums = [draw[c] for c in number_cols if pd.notna(draw[c])]
          if num in draw_nums:
            count += 1
        row_stats[f"freq_{interval}"] = count

      past_offsets = []
      limit_range = min(20, len(df) - 1)
      for idx in range(1, limit_range + 1):
        past_row = df.iloc[idx]
        past_nums = [
            int(past_row[c]) for c in number_cols if pd.notna(past_row[c])
        ]
        if num in past_nums:
          past_offsets.append(str(idx))

      if past_offsets:
        row_stats["history"] = ", ".join([f"{pos}η" for pos in past_offsets])
      else:
        row_stats["history"] = "Εκτός 20άδας"

      stats_data.append(row_stats)

    return pd.DataFrame(stats_data)

  def get_last_three_draws_details(self, df, number_cols):
    if df is None or len(df) < 4:
      return (
          "Δεν υπάρχουν αρκετές κληρώσεις στη βάση (απαιτούνται τουλάχιστον 4)."
      )

    last_3 = df.head(3)
    details_text = (
        "--- ΚΑΘΥΣΤΕΡΗΣΗ (ΑΜΕΣΩΣ ΠΡΟΗΓΟΥΜΕΝΗ ΕΜΦΑΝΙΣΗ) ΤΩΝ 3 ΤΕΛΕΥΤΑΙΩΝ"
        " ΚΛΗΡΩΣΕΩΝ ---\n\n"
    )

    for idx, row in last_3.iterrows():
      draw_id = row.get("draw_id", "N/A")
      draw_date = row.get("draw_date", "N/A")
      current_nums = [int(row[c]) for c in number_cols if pd.notna(row[c])]

      details_text += (
          f"Κλήρωση ID: {draw_id} (Ημερομηνία: {draw_date}) | Αριθμοί:"
          f" {current_nums}\n"
      )

      current_position = df.index[df["draw_id"] == draw_id].tolist()
      if not current_position:
        continue
      curr_idx = current_position[0]

      for num in current_nums:
        delay_count = 0
        found_prev = False

        for p_idx in range(curr_idx + 1, len(df)):
          delay_count += 1
          past_row = df.iloc[p_idx]
          past_nums = [
              int(past_row[c]) for c in number_cols if pd.notna(past_row[c])
          ]
          if num in past_nums:
            found_prev = True
            break

        if found_prev:
          details_text += (
              f"   • Αριθμός {num:2d} ➔ Αμέσως προηγούμενη εμφάνιση: {delay_count}η"
              " κλήρωση πριν\n"
          )
        else:
          details_text += (
              f"   • Αριθμός {num:2d} ➔ Δεν βρέθηκε προηγούμενη εμφάνιση"
              " στο ιστορικό\n"
          )
      details_text += "-" * 75 + "\n"

    return details_text


class LotteryDBEvaluator:

  def __init__(self, db_path="lottery.db", game_type="joker"):
    self.db_path = db_path
    self.game_type = game_type
    self.weights = {
        5: {0: 0.556, 1: 0.348, 2: 0.084, 3: 0.012},
        10: {0: 0.307, 1: 0.385, 2: 0.217, 3: 0.091},
        15: {0: 0.169, 1: 0.321, 2: 0.283, 3: 0.227},
        20: {0: 0.096, 1: 0.231, 2: 0.281, 3: 0.393},
    }
    self.window_weights = {5: 0.15, 10: 0.25, 15: 0.30, 20: 0.30}

  def fetch_recent_draws(self, limit=20):
    conn = sqlite3.connect(self.db_path)
    query = """
            SELECT num1, num2, num3, num4, num5 
            FROM draws 
            WHERE game_type = ?
            ORDER BY draw_date DESC, draw_id DESC 
            LIMIT ?
        """
    try:
      df = pd.read_sql_query(query, conn, params=(self.game_type, limit))
    except Exception:
      df = pd.DataFrame()
    finally:
      conn.close()
    return df

  def get_number_counts(self, recent_df):
    windows = [5, 10, 15, 20]
    number_history = {}
    max_limit = 45 if self.game_type == "joker" else 49
    all_nums = range(1, max_limit + 1)

    for w in windows:
      subset = recent_df.head(w)
      if not subset.empty:
        flattened = subset.values.flatten()
        counts = pd.Series(flattened).dropna().value_counts()
      else:
        counts = pd.Series(dtype=int)

      for num in all_nums:
        if num not in number_history:
          number_history[num] = {}
        hit_count = int(counts.get(num, 0))
        number_history[num][w] = min(hit_count, 3)

    return number_history

  def evaluate_number(self, num, history):
    num_hist = history.get(num, {5: 0, 10: 0, 15: 0, 20: 0})
    score = 0.0
    for w, weight_factor in self.window_weights.items():
      hits = num_hist.get(w, 0)
      prob = self.weights[w].get(hits, 0.0)
      score += prob * weight_factor
    return score

  def evaluate_combination(self, combination):
    recent_df = self.fetch_recent_draws(limit=20)
    if recent_df.empty:
      return None, "Δεν βρέθηκαν δεδομένα στη βάση."

    history = self.get_number_counts(recent_df)
    total_score = 0.0
    details = {}

    for num in combination:
      num_score = self.evaluate_number(num, history)
      details[num] = num_score
      total_score += num_score

    avg_score = total_score / len(combination) if combination else 0
    return round(avg_score, 4), details


# --- 2. STREAMLIT WEB INTERFACE ---

st.set_page_config(
    page_title="Lottery Unified Analyzer & Estimator",
    page_icon="🎰",
    layout="wide",
)

# Αρχικοποίηση αντικειμένων στο session state
if "analyzer" not in st.session_state:
  st.session_state.analyzer = LotteryFrequencyAnalyzer("lottery.db")

if "evaluator" not in st.session_state:
  st.session_state.evaluator = LotteryDBEvaluator(
      "lottery.db", game_type="joker"
  )
  st.session_state.analyzer.update_database_from_opap("joker")

st.title("🎰 Lottery Frequency Analyzer & Probability Estimator")

# Γενικό Sidebar για επιλογή παιχνιδιού και ανανέωση
st.sidebar.header("⚙️ Ρυθμίσεις Παιχνιδιού")
game_choice = st.sidebar.selectbox(
    "Επιλογή Παιχνιδιού:",
    options=["joker", "lotto"],
    format_func=lambda x: "Τζόκερ (1-45)" if x == "joker" else "Λόττο (1-49)",
)

# Ενημέρωση των classes με την επιλογή του χρήστη
st.session_state.evaluator.game_type = game_choice
max_limit = 45 if game_choice == "joker" else 49

if st.sidebar.button("🔄 Ανανέωση Βάσης από ΟΠΑΠ"):
  success, msg = st.session_state.analyzer.update_database_from_opap(
      game_choice
  )
  if success:
    st.sidebar.success(msg)
  else:
    st.sidebar.error(msg)

# Δημιουργία Tabs για τις δύο βασικές λειτουργίες
tab1, tab2 = st.tabs(
    ["📊 Ανάλυση Συχνότητας & Καθυστέρησης", "🎯 Εκτίμηση Πιθανοτήτων Συνδυασμών"]
)

# --- TAB 1: ΑΝΑΛΥΣΗ ΣΥΧΝΟΤΗΤΑΣ & ΚΑΘΥΣΤΕΡΗΣΗΣ ---
with tab1:
  st.subheader("Συχνότητες & Εμφανίσεις (Πρώτο Πρόγραμμα)")

  # Φίλτρα συχνότητας στο πάνω μέρος του Tab 1
  col_f1, col_f2, col_f3 = st.columns([1, 1, 2])
  with col_f1:
    f5_filter = st.text_input("Φίλτρο Freq (5):", value="")
  with col_f2:
    f20_filter = st.text_input("Φίλτρο Freq (20):", value="")

  df_draws = st.session_state.analyzer.load_draws(game_choice)
  if not df_draws.empty:
    number_cols = ["num1", "num2", "num3", "num4", "num5"]
    intervals = [5, 10, 15, 20]
    stats_df = st.session_state.analyzer.get_appearance_counts(
        df_draws, number_cols, intervals
    )

    # Εφαρμογή φίλτρων αν έχουν συμπληρωθεί
    if f5_filter.strip().isdigit():
      stats_df = stats_df[stats_df["freq_5"] == int(f5_filter.strip())]
    if f20_filter.strip().isdigit():
      stats_df = stats_df[stats_df["freq_20"] == int(f20_filter.strip())]

    # Εμφάνιση πίνακα στατιστικών
    st.dataframe(
        stats_df.rename(
            columns={
                "number": "Αριθμός",
                "freq_5": "Εμφανίσεις (5)",
                "freq_10": "Εμφανίσεις (10)",
                "freq_15": "Εμφανίσεις (15)",
                "freq_20": "Εμφανίσεις (20)",
                "history": "Εμφανίσεις στις προηγούμενες 20 κληρώσεις",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

    st.divider()

    # Πληροφορίες καθυστέρησης τελευταίων 3 κληρώσεων
    st.subheader(
        "Αμέσως Προηγούμενη Εμφάνιση (Καθυστέρηση) στις Τελευταίες 3 Κληρώσεις"
    )
    delay_details = st.session_state.analyzer.get_last_three_draws_details(
        df_draws, number_cols
    )
    st.text(delay_details)
  else:
    st.warning("Δεν βρέθηκαν δεδομένα στη βάση.")

# --- TAB 2: ΕΚΤΙΜΗΣΗ ΠΙΘΑΝΟΤΗΤΩΝ ΣΥΝΔΥΑΣΜΩΝ ---
with tab2:
  st.subheader("Έλεγχος & Εκτίμηση Πιθανοτήτων (Δεύτερο Πρόγραμμα)")
  st.markdown(
      f"Επιλέξτε από **1 έως 10 αριθμούς** (Όριο παιχνιδιού: 1 έως {max_limit})."
  )

  all_numbers = list(range(1, max_limit + 1))

  # Χρήση session state για αποθήκευση της επιλογής ανάμεσα στα reruns
  if "selected_nums" not in st.session_state:
    st.session_state.selected_nums = [5, 12, 18, 25, 33]

  # Καθαρισμός τυχόν αριθμών που υπερβαίνουν το νέο όριο αν άλλαξε το παιχνίδι
  st.session_state.selected_nums = [
      n for n in st.session_state.selected_nums if n <= max_limit
  ]

  selected_numbers = st.multiselect(
      "Αριθμοί:",
      options=all_numbers,
      default=st.session_state.selected_nums,
      key="multiselect_nums",
  )

  # Κουμπιά γρήγορης επιλογής / καθαρισμού
  col_b1, col_b2 = st.columns(2)
  with col_b1:
    if st.button("🎲 Τυχαία Επιλογή (5)"):
      st.session_state.selected_nums = sorted(random.sample(all_numbers, 5))
      st.rerun()
  with col_b2:
    if st.button("🗑️ Καθαρισμός"):
      st.session_state.selected_nums = []
      st.rerun()

  st.divider()

  if st.button("📊 Εκτίμηση Πιθανοτήτων Συνδυασμού", type="primary"):
    if not selected_numbers:
      st.warning("Παρακαλώ επιλέξτε τουλάχιστον έναν αριθμό.")
    elif len(selected_numbers) > 10:
      st.warning("Μπορείτε να επιλέξετε μέχρι 10 αριθμούς το μέγιστο.")
    else:
      avg_score, details = st.session_state.evaluator.evaluate_combination(
          selected_numbers
      )

      if avg_score is None:
        st.error(details)
      else:
        st.success("Η εκτίμηση ολοκληρώθηκε επιτυχώς!")

        st.metric(
            label="Μέσος Όρος Σκορ / Πιθανότητας Συνδυασμού",
            value=f"{avg_score:.4f}",
        )

        st.markdown("### 📋 Αναλυτική Εκτίμηση ανά Αριθμό")

        # Εμφάνιση αποτελεσμάτων σε 2 στήλες
        items = list(details.items())
        col_res1, col_res2 = st.columns(2)
        mid_idx = (len(items) + 1) // 2

        with col_res1:
          for num, score in items[:mid_idx]:
            st.markdown(f"• **Αριθμός {num:2d}** ➔ `{score:.4f}`")

        with col_res2:
          for num, score in items[mid_idx:]:
            st.markdown(f"• **Αριθμός {num:2d}** ➔ `{score:.4f}`")