import tkinter as tk
from tkinter import messagebox

root = tk.Tk()
root.title("To-Do List") 
root.geometry("300x400") 

tasks = []

def add_task():
    """Adds a task to the list."""
    task = task_entry.get() 
    if task:
        tasks.append(task) 
        task_listbox.insert(tk.END, task)
        task_entry.delete(0, tk.END)
    else:
        messagebox.showwarning("Warning", "Task cannot be empty!")

def remove_task():
    """Removes selected task from the list."""
    try:
        selected_task_index = task_listbox.curselection()[0] 
        task_listbox.delete(selected_task_index) 
        del tasks[selected_task_index]
    except IndexError:
        messagebox.showwarning("Warning", "No task selected!") 


task_entry = tk.Entry(root, width=30) 
task_entry.pack(pady=10) 

add_button = tk.Button(root, text="Add Task", command=add_task) 
add_button.pack()  

remove_button = tk.Button(root, text="Remove Task", command=remove_task) 
remove_button.pack() 

task_listbox = tk.Listbox(root, width=40, height=15)
task_listbox.pack(pady=10)


root.mainloop()