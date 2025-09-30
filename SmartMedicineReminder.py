"""
Smart Medicine Reminder with Stock Tracker
File: smart_medicine_reminder.py

Features:
- Tkinter GUI to add/edit/delete medicines
- Each medicine: name, dosage notes, times (comma-separated HH:MM), quantity in stock, low-stock threshold
- SQLite backend (medicines table + logs)
- Background reminder scheduler (checks every 30 seconds)
- Desktop notifications using plyer (falls back to Tkinter popup)
- Mark "Taken" which decrements stock and logs the action
- Low-stock alert notifications
- Export/Import CSV

Dependencies:
- Python 3.8+
- pip install plyer

Run:
python smart_medicine_reminder.py

Note: On Linux systems, desktop notifications may require a notification daemon. On Windows, plyer works out of the box. If plyer isn't available, the app will still work with popup dialogs.

"""

import sqlite3
import threading
import time
from datetime import datetime, date
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import csv
import os

try:
    from plyer import notification
    PLYER_AVAILABLE = True
except Exception:
    PLYER_AVAILABLE = False

DB_FILE = 'med_tracker.db'
CHECK_INTERVAL_SECONDS = 30  # how often background thread checks reminders

# --------------------- Database ---------------------
class Database:
    def __init__(self, db_file=DB_FILE):
        self.conn = sqlite3.connect(db_file, check_same_thread=False)
        self.create_tables()

    def create_tables(self):
        cur = self.conn.cursor()
        cur.execute('''
            CREATE TABLE IF NOT EXISTS medicines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                dosage TEXT,
                times TEXT, -- comma separated HH:MM
                quantity INTEGER DEFAULT 0,
                low_threshold INTEGER DEFAULT 1
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                med_id INTEGER,
                action TEXT,
                ts TEXT
            )
        ''')
        self.conn.commit()

    def add_medicine(self, name, dosage, times, quantity, low_threshold):
        cur = self.conn.cursor()
        cur.execute('INSERT INTO medicines (name,dosage,times,quantity,low_threshold) VALUES (?,?,?,?,?)',
                    (name, dosage, times, quantity, low_threshold))
        self.conn.commit()

    def update_medicine(self, med_id, name, dosage, times, quantity, low_threshold):
        cur = self.conn.cursor()
        cur.execute('UPDATE medicines SET name=?, dosage=?, times=?, quantity=?, low_threshold=? WHERE id=?',
                    (name, dosage, times, quantity, low_threshold, med_id))
        self.conn.commit()

    def delete_medicine(self, med_id):
        cur = self.conn.cursor()
        cur.execute('DELETE FROM medicines WHERE id=?', (med_id,))
        self.conn.commit()

    def list_medicines(self):
        cur = self.conn.cursor()
        cur.execute('SELECT id, name, dosage, times, quantity, low_threshold FROM medicines')
        return cur.fetchall()

    def get_medicine(self, med_id):
        cur = self.conn.cursor()
        cur.execute('SELECT id, name, dosage, times, quantity, low_threshold FROM medicines WHERE id=?', (med_id,))
        return cur.fetchone()

    def decrement_stock(self, med_id):
        cur = self.conn.cursor()
        cur.execute('UPDATE medicines SET quantity = quantity - 1 WHERE id=? AND quantity>0', (med_id,))
        changed = cur.rowcount
        if changed:
            self.conn.commit()
            self.log_action(med_id, 'taken')
        return changed

    def log_action(self, med_id, action):
        cur = self.conn.cursor()
        cur.execute('INSERT INTO logs (med_id, action, ts) VALUES (?,?,?)', (med_id, action, datetime.now().isoformat()))
        self.conn.commit()

    def export_csv(self, path):
        meds = self.list_medicines()
        with open(path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['id','name','dosage','times','quantity','low_threshold'])
            writer.writerows(meds)

    def import_csv(self, path):
        with open(path, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            cur = self.conn.cursor()
            for row in reader:
                # simple upsert by id if present
                if row.get('id'):
                    cur.execute('REPLACE INTO medicines (id,name,dosage,times,quantity,low_threshold) VALUES (?,?,?,?,?,?)',
                                (row.get('id'), row.get('name'), row.get('dosage'), row.get('times') or '', int(row.get('quantity') or 0), int(row.get('low_threshold') or 1)))
                else:
                    cur.execute('INSERT INTO medicines (name,dosage,times,quantity,low_threshold) VALUES (?,?,?,?,?)',
                                (row.get('name'), row.get('dosage'), row.get('times') or '', int(row.get('quantity') or 0), int(row.get('low_threshold') or 1)))
            self.conn.commit()

# --------------------- Notification helper ---------------------

def notify(title, message):
    if PLYER_AVAILABLE:
        try:
            notification.notify(title=title, message=message, timeout=7)
            return
        except Exception:
            pass
    # fallback: simple tkinter popup
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(title, message)
        root.destroy()
    except Exception:
        print(f"NOTIFY - {title}: {message}")

# --------------------- Background scheduler ---------------------
class ReminderThread(threading.Thread):
    def __init__(self, db, stop_event):
        super().__init__(daemon=True)
        self.db = db
        self.stop_event = stop_event
        self.already_alerted = {}  # med_id -> set of 'YYYY-MM-DD HH:MM' to avoid duplicate alerts in short time

    def run(self):
        while not self.stop_event.is_set():
            try:
                now = datetime.now()
                now_str = now.strftime('%H:%M')
                meds = self.db.list_medicines()
                for med in meds:
                    med_id, name, dosage, times_str, qty, low_threshold = med
                    times_list = [t.strip() for t in (times_str or '').split(',') if t.strip()]
                    for t in times_list:
                        if t == now_str:
                            key = f"{med_id}-{date.today().isoformat()}-{t}"
                            if key not in self.already_alerted:
                                # Notify
                                notify(f"Medicine Reminder: {name}", f"Time to take {name}. Dosage: {dosage or 'check label'}")
                                self.db.log_action(med_id, f'reminder_{t}')
                                self.already_alerted[key] = True
                        # cleanup keys older than today
                # low stock alerts
                for med in meds:
                    med_id, name, dosage, times_str, qty, low_threshold = med
                    if qty is None:
                        qty = 0
                    if qty <= (low_threshold or 1):
                        key = f"low-{med_id}-{date.today().isoformat()}"
                        if key not in self.already_alerted:
                            notify(f"Low stock: {name}", f"Only {qty} left for {name}. Please refill soon.")
                            self.already_alerted[key] = True
                # remove keys older than 2 days
                for k in list(self.already_alerted.keys()):
                    # keep keys for today and yesterday only
                    if date.today().isoformat() not in k:
                        del self.already_alerted[k]
            except Exception as e:
                print('Reminder thread error:', e)
            # wait
            self.stop_event.wait(CHECK_INTERVAL_SECONDS)

# --------------------- GUI ---------------------
class App:
    def __init__(self, root):
        self.root = root
        self.root.title('Smart Medicine Reminder & Stock Tracker')
        self.db = Database()
        self.stop_event = threading.Event()
        self.reminder_thread = ReminderThread(self.db, self.stop_event)
        self.reminder_thread.start()
        self.create_widgets()
        self.refresh_list()

    def create_widgets(self):
        frm = ttk.Frame(self.root, padding=10)
        frm.grid(row=0, column=0, sticky='nsew')
        self.root.rowconfigure(0, weight=1)
        self.root.columnconfigure(0, weight=1)

        # Left: form
        form = ttk.LabelFrame(frm, text='Add / Edit Medicine')
        form.grid(row=0, column=0, sticky='nw', padx=5, pady=5)

        ttk.Label(form, text='Name:').grid(row=0, column=0, sticky='w')
        self.name_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.name_var, width=30).grid(row=0, column=1, sticky='w')

        ttk.Label(form, text='Dosage/Notes:').grid(row=1, column=0, sticky='w')
        self.dosage_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.dosage_var, width=30).grid(row=1, column=1, sticky='w')

        ttk.Label(form, text='Times (HH:MM, comma sep):').grid(row=2, column=0, sticky='w')
        self.times_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.times_var, width=30).grid(row=2, column=1, sticky='w')

        ttk.Label(form, text='Quantity:').grid(row=3, column=0, sticky='w')
        self.qty_var = tk.IntVar(value=0)
        ttk.Entry(form, textvariable=self.qty_var, width=10).grid(row=3, column=1, sticky='w')

        ttk.Label(form, text='Low threshold:').grid(row=4, column=0, sticky='w')
        self.low_var = tk.IntVar(value=1)
        ttk.Entry(form, textvariable=self.low_var, width=10).grid(row=4, column=1, sticky='w')

        self.save_btn = ttk.Button(form, text='Add Medicine', command=self.save_medicine)
        self.save_btn.grid(row=5, column=0, pady=6)
        self.clear_btn = ttk.Button(form, text='Clear', command=self.clear_form)
        self.clear_btn.grid(row=5, column=1, pady=6, sticky='w')

        # Right: list
        list_frame = ttk.LabelFrame(frm, text='Medicines')
        list_frame.grid(row=0, column=1, sticky='nsew', padx=5, pady=5)
        frm.columnconfigure(1, weight=1)
        list_frame.rowconfigure(0, weight=1)
        list_frame.columnconfigure(0, weight=1)

        cols = ('id','name','dosage','times','qty','low')
        self.tree = ttk.Treeview(list_frame, columns=cols, show='headings', selectmode='browse')
        for c, h in zip(cols, ('ID','Name','Dosage','Times','Quantity','Low')):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=100, anchor='center')
        self.tree.grid(row=0, column=0, sticky='nsew')

        scrollbar = ttk.Scrollbar(list_frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        scrollbar.grid(row=0, column=1, sticky='ns')

        btns = ttk.Frame(list_frame)
        btns.grid(row=1, column=0, sticky='ew', pady=6)
        ttk.Button(btns, text='Edit', command=self.edit_selected).grid(row=0, column=0, padx=4)
        ttk.Button(btns, text='Delete', command=self.delete_selected).grid(row=0, column=1, padx=4)
        ttk.Button(btns, text='Mark Taken', command=self.mark_taken).grid(row=0, column=2, padx=4)
        ttk.Button(btns, text='Export CSV', command=self.export_csv).grid(row=0, column=3, padx=4)
        ttk.Button(btns, text='Import CSV', command=self.import_csv).grid(row=0, column=4, padx=4)

    def save_medicine(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning('Validation', 'Name is required')
            return
        dosage = self.dosage_var.get().strip()
        times = self.times_var.get().strip()
        try:
            qty = int(self.qty_var.get())
        except Exception:
            qty = 0
        try:
            low = int(self.low_var.get())
        except Exception:
            low = 1
        if getattr(self, 'editing_id', None):
            self.db.update_medicine(self.editing_id, name, dosage, times, qty, low)
            messagebox.showinfo('Saved', 'Medicine updated')
            del self.editing_id
            self.save_btn.config(text='Add Medicine')
        else:
            self.db.add_medicine(name, dosage, times, qty, low)
            messagebox.showinfo('Added', 'Medicine added')
        self.clear_form()
        self.refresh_list()

    def clear_form(self):
        self.name_var.set('')
        self.dosage_var.set('')
        self.times_var.set('')
        self.qty_var.set(0)
        self.low_var.set(1)
        if getattr(self, 'editing_id', None):
            del self.editing_id
            self.save_btn.config(text='Add Medicine')

    def refresh_list(self):
        for r in self.tree.get_children():
            self.tree.delete(r)
        for med in self.db.list_medicines():
            med_id, name, dosage, times, qty, low = med
            self.tree.insert('', 'end', values=(med_id, name, dosage, times, qty, low))

    def edit_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0])['values']
        med_id = vals[0]
        med = self.db.get_medicine(med_id)
        if med:
            self.editing_id = med[0]
            self.name_var.set(med[1])
            self.dosage_var.set(med[2] or '')
            self.times_var.set(med[3] or '')
            self.qty_var.set(med[4] or 0)
            self.low_var.set(med[5] or 1)
            self.save_btn.config(text='Update Medicine')

    def delete_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0])['values']
        med_id = vals[0]
        if messagebox.askyesno('Confirm', 'Delete selected medicine?'):
            self.db.delete_medicine(med_id)
            self.refresh_list()

    def mark_taken(self):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0])['values']
        med_id = vals[0]
        changed = self.db.decrement_stock(med_id)
        if changed:
            messagebox.showinfo('Taken', 'Marked as taken and stock reduced by 1')
        else:
            messagebox.showwarning('No stock', 'Stock is already 0')
        self.refresh_list()

    def export_csv(self):
        path = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV','*.csv')])
        if not path:
            return
        try:
            self.db.export_csv(path)
            messagebox.showinfo('Exported', f'Exported to {path}')
        except Exception as e:
            messagebox.showerror('Error', str(e))

    def import_csv(self):
        path = filedialog.askopenfilename(filetypes=[('CSV','*.csv')])
        if not path:
            return
        try:
            self.db.import_csv(path)
            messagebox.showinfo('Imported', f'Imported from {path}')
            self.refresh_list()
        except Exception as e:
            messagebox.showerror('Error', str(e))

    def on_close(self):
        if messagebox.askokcancel('Quit','Are you sure you want to quit?'):
            self.stop_event.set()
            self.root.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    app = App(root)
    root.protocol('WM_DELETE_WINDOW', app.on_close)
    root.mainloop()
