"""
Video Editor v4 - Full GUI with Timeline Drag & Drop (Tkinter + ttkbootstrap + MoviePy)

Features:
- Giao diện tiếng Việt
- Chọn video, thêm vào timeline dưới dạng block
- Kéo thả (drag) block theo timeline (đổi vị trí) để sắp xếp thứ tự/offset
- Thay đổi độ dài block bằng kéo tay cầm (resize)
- Click chọn block, menu chuột phải: Cắt (split), Xóa, Chỉnh thời lượng
- Playhead (dòng đỏ) hiển thị và nhảy khi preview
- Preview video trong app (khung preview, không có âm thanh)
- Export: ghép các đoạn clip theo timeline thành một file output bằng MoviePy

HDSD:
1) Tạo virtualenv + cài thư viện:
   pip install moviepy opencv-python pillow ttkbootstrap
2) Cần ffmpeg trong PATH (hệ thống). MoviePy dùng ffmpeg.
3) Chạy: python video_editor_v4_full_gui.py

Lưu ý:
- Đây là prototype đầy đủ chức năng timeline cơ bản. Một số tính năng chuyên nghiệp
  (transition, audio mixing nâng cao, undo/redo timeline, timeline zoom sâu) có thể cần mở rộng.
- Preview dùng iter_frames để cập nhật frame realtime (không có âm thanh)

"""

import os
import threading
import time
import math
import random
from tkinter import filedialog, simpledialog, messagebox
import tkinter as tk
from PIL import Image, ImageTk
import ttkbootstrap as tb
from ttkbootstrap.constants import *
from tkvideo import tkvideo
import tempfile

from moviepy import VideoFileClip, concatenate_videoclips
import cv2

# ---------- CẤU HÌNH TIMELINE ----------
PIXELS_PER_SECOND = 120   # scale timeline: pixels per second (zoom level)
TIMELINE_HEIGHT = 120
TRACK_PADDING = 8
BLOCK_MIN_SECONDS = 0.5
DEFAULT_BLOCK_SECONDS = 5.0

# ---------- LỚP DỰNG DỮ LIỆU CHO BLOCK (CLIP) ----------
class TimelineBlock:
    def __init__(self, canvas, x, y, width, height, source_path, src_start=0.0, duration=None):
        self.canvas = canvas
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.source_path = source_path
        self.src_start = float(src_start)
        self.duration = duration  # seconds (the length displayed on timeline)
        self.selected = False

        # canvas items
        self.rect = None
        self.text = None
        self.handle = None
        self.create_visuals()

    def create_visuals(self):
        c = self.canvas
        # main rectangle
        self.rect = c.create_rectangle(self.x, self.y, self.x + self.width, self.y + self.height,
                                       fill="#2b7de9", outline="#103e7a", width=2)
        # label (filename + duration)
        fname = os.path.basename(self.source_path)
        label = f"{fname}\n{self.duration:.2f}s" if self.duration else fname
        self.text = c.create_text(self.x + 6, self.y + 6, anchor='nw', text=label, fill='white', font=("Segoe UI", 9))
        # resize handle at right
        self.handle = c.create_rectangle(self.x + self.width - 8, self.y, self.x + self.width, self.y + self.height,
                                         fill="#0b63d6", outline="#063f9a")
        # tag for grouping
        c.addtag_withtag('block', self.rect)
        c.addtag_withtag('block', self.text)
        c.addtag_withtag('block', self.handle)

    def update_visuals(self):
        c = self.canvas
        c.coords(self.rect, self.x, self.y, self.x + self.width, self.y + self.height)
        c.coords(self.text, self.x + 6, self.y + 6)
        # update label
        if self.duration is not None:
            fname = os.path.basename(self.source_path)
            label = f"{fname}\n{self.duration:.2f}s"
            c.itemconfig(self.text, text=label)
        c.coords(self.handle, self.x + self.width - 8, self.y, self.x + self.width, self.y + self.height)

    def contains(self, canvas_item):
        return canvas_item in (self.rect, self.text, self.handle)

    def left_seconds(self):
        return self.x / PIXELS_PER_SECOND

    def set_left_seconds(self, s):
        self.x = s * PIXELS_PER_SECOND
        self.update_visuals()

    def set_duration_seconds(self, dur):
        self.duration = max(BLOCK_MIN_SECONDS, dur)
        self.width = self.duration * PIXELS_PER_SECOND
        self.update_visuals()

    def get_subclip(self):
        # returns (source_path, src_start, duration)
        return (self.source_path, self.src_start, self.duration)

# ---------- LỚP TIMELINE CANVAS (vẽ, sự kiện drag/drop) ----------
class TimelineCanvas(tk.Canvas):
    def __init__(self, master, **kwargs):
        super().__init__(master, height=TIMELINE_HEIGHT, bg="#111111", highlightthickness=0, **kwargs)
        self.blocks = []
        self.selected_block = None
        self.drag_data = {'x': 0, 'item': None, 'mode': None, 'orig_x': 0}
        self.playhead = None
        self.playhead_x = 0

        self.configure(scrollregion=(0,0,5000,TIMELINE_HEIGHT))
        # draw time ruler
        self.draw_ruler()

        # bind events
        self.bind('<ButtonPress-1>', self.on_press)
        self.bind('<B1-Motion>', self.on_motion)
        self.bind('<ButtonRelease-1>', self.on_release)
        self.bind('<Button-3>', self.on_right_click)

    def draw_ruler(self):
        # simple tick marks every second
        w = 5000
        for i in range(0, int(w/PIXELS_PER_SECOND)):
            x = i * PIXELS_PER_SECOND
            self.create_line(x, TIMELINE_HEIGHT-20, x, TIMELINE_HEIGHT-10, fill="#444444")
            if i % 5 == 0:
                self.create_text(x+2, TIMELINE_HEIGHT-30, text=str(i)+'s', anchor='nw', fill="#aaaaaa", font=("Segoe UI", 8))

    def add_block_from_file(self, filepath, insert_seconds=None):
        try:
            clip = VideoFileClip(filepath)
            duration = min(DEFAULT_BLOCK_SECONDS, clip.duration)
            clip.close()
        except Exception as e:
            duration = DEFAULT_BLOCK_SECONDS
        # compute position
        left = 0 if insert_seconds is None else insert_seconds
        x = left * PIXELS_PER_SECOND
        y = TRACK_PADDING
        width = duration * PIXELS_PER_SECOND
        block = TimelineBlock(self, x, y, width, TIMELINE_HEIGHT - 2 * TRACK_PADDING, filepath, src_start=0.0, duration=duration)
        self.blocks.append(block)
        self.tag_bind(block.rect, '<Enter>', lambda e, b=block: self.on_block_enter(b))
        self.tag_bind(block.rect, '<Leave>', lambda e, b=block: self.on_block_leave(b))
        return block

    def on_block_enter(self, block):
        pass
    def on_block_leave(self, block):
        pass

    def find_block_by_item(self, item):
        for b in self.blocks:
            if b.contains(item):
                return b
        return None

    def on_press(self, event):
        # find clicked item
        item = self.find_closest(self.canvasx(event.x), self.canvasy(event.y))[0]
        block = self.find_block_by_item(item)
        if block:
            self.select_block(block)
            # determine if clicked on handle
            if item == block.handle:
                # resize mode
                self.drag_data['mode'] = 'resize'
                self.drag_data['orig_x'] = block.x
                self.drag_data['item'] = block
                self.drag_data['x'] = self.canvasx(event.x)
            else:
                # drag mode (move)
                self.drag_data['mode'] = 'move'
                self.drag_data['item'] = block
                self.drag_data['x'] = self.canvasx(event.x)
                self.drag_data['orig_x'] = block.x
        else:
            # clicked empty space: move playhead
            self.move_playhead(self.canvasx(event.x))
            self.deselect_all()

    def on_motion(self, event):
        if not self.drag_data['item']:
            return
        dx = self.canvasx(event.x) - self.drag_data['x']
        block = self.drag_data['item']
        if self.drag_data['mode'] == 'move':
            new_x = max(0, self.drag_data['orig_x'] + dx)
            block.x = new_x
            block.update_visuals()
        elif self.drag_data['mode'] == 'resize':
            new_width = max(PIXELS_PER_SECOND * BLOCK_MIN_SECONDS, self.drag_data['item'].width + dx)
            block.width = new_width
            block.duration = block.width / PIXELS_PER_SECOND
            self.drag_data['x'] = self.canvasx(event.x)
            self.drag_data['orig_x'] = block.x
            block.update_visuals()

    def on_release(self, event):
        self.drag_data = {'x': 0, 'item': None, 'mode': None, 'orig_x': 0}

    def on_right_click(self, event):
        # show context menu if clicked on block
        item = self.find_closest(self.canvasx(event.x), self.canvasy(event.y))[0]
        block = self.find_block_by_item(item)
        if block:
            menu = tk.Menu(self, tearoff=0)
            menu.add_command(label="Cắt (split)", command=lambda b=block: self.split_block_dialog(b))
            menu.add_command(label="Chỉnh thời lượng", command=lambda b=block: self.edit_block_dialog(b))
            menu.add_command(label="Xóa", command=lambda b=block: self.delete_block(b))
            menu.post(event.x_root, event.y_root)

    def split_block_dialog(self, block):
        # ask split offset in seconds relative to start of block
        ans = simpledialog.askfloat("Cắt clip", "Cắt tại (giây) từ đầu clip:", minvalue=0.0, maxvalue=block.duration)
        if ans is None:
            return
        self.split_block(block, ans)

    def split_block(self, block, offset_seconds):
        # create second block after offset
        if offset_seconds <= 0 or offset_seconds >= block.duration:
            return
        # first part keeps original x, width = offset
        first_dur = offset_seconds
        second_dur = block.duration - offset_seconds
        # adjust current block
        block.set_duration_seconds(first_dur)
        # new block placed right after
        new_left = (block.x + block.width) / PIXELS_PER_SECOND
        new_block = TimelineBlock(self, new_left * PIXELS_PER_SECOND, TRACK_PADDING, second_dur * PIXELS_PER_SECOND, TIMELINE_HEIGHT-2*TRACK_PADDING,
                                  block.source_path, src_start=block.src_start + offset_seconds, duration=second_dur)
        self.blocks.append(new_block)

    def edit_block_dialog(self, block):
        # allow user to set new duration and source start
        new_start = simpledialog.askfloat("Chỉnh start nguồn", "Bắt đầu trong file nguồn (giây):", initialvalue=block.src_start, minvalue=0.0)
        if new_start is None:
            return
        new_dur = simpledialog.askfloat("Chỉnh độ dài", "Độ dài (giây):", initialvalue=block.duration, minvalue=BLOCK_MIN_SECONDS)
        if new_dur is None:
            return
        block.src_start = new_start
        block.set_duration_seconds(new_dur)

    def delete_block(self, block):
        # remove visual items and from list
        items = [block.rect, block.text, block.handle]
        for it in items:
            try:
                self.delete(it)
            except Exception:
                pass
        if block in self.blocks:
            self.blocks.remove(block)
        self.selected_block = None

    def select_block(self, block):
        self.deselect_all()
        self.selected_block = block
        # highlight
        self.itemconfig(block.rect, outline="#ffd966", width=3)

    def deselect_all(self):
        for b in self.blocks:
            try:
                self.itemconfig(b.rect, outline="#103e7a", width=2)
            except Exception:
                pass
        self.selected_block = None

    def move_playhead(self, x):
        if self.playhead:
            self.delete(self.playhead)
        self.playhead_x = max(0, x)
        self.playhead = self.create_line(self.playhead_x, 0, self.playhead_x, TIMELINE_HEIGHT, fill="#ff3333", width=2)

    def get_timeline_sequence(self):
        # return list of (left_seconds, TimelineBlock) sorted by left_seconds
        pairs = [(b.left_seconds(), b) for b in self.blocks]
        pairs.sort(key=lambda p: p[0])
        return pairs

# ---------- APP CHÍNH ----------
class VideoEditorApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Video Editor - Timeline Drag & Drop")
        self.root.geometry("1200x800")

        # top frame controls
        top = tb.Frame(root, padding=8)
        top.pack(side=TOP, fill=X)

        tb.Button(top, text="Chọn video và thêm vào timeline", bootstyle=PRIMARY, command=self.add_video_to_timeline).pack(side=LEFT, padx=6)
        tb.Button(top, text="Thêm sample (random)", bootstyle=SECONDARY, command=self.add_random_sample).pack(side=LEFT, padx=6)

        # presets
        self.presets = {"TikTok (9:16)": (1080,1920), "YouTube (16:9)": (1920,1080), "Instagram (1:1)": (1080,1080)}
        self.preset_var = tb.StringVar(value="TikTok (9:16)")
        tb.Label(top, text="Preset:").pack(side=LEFT, padx=(12,4))
        tb.Combobox(top, textvariable=self.preset_var, values=list(self.presets.keys()), state='readonly', width=18).pack(side=LEFT)

        tb.Button(top, text="Preview toàn bộ timeline", bootstyle=INFO, command=self.preview_timeline).pack(side=LEFT, padx=6)
        tb.Button(top, text="Xuất video (Export)", bootstyle=SUCCESS, command=self.export_timeline).pack(side=LEFT, padx=6)

        # main frames
        mid = tb.Frame(root)
        mid.pack(side=TOP, fill=BOTH, expand=True)

        # left: timeline canvas + scrollbar
        left_frame = tb.Frame(mid)
        left_frame.pack(side=TOP, fill=BOTH, expand=True)

        self.timeline_canvas = TimelineCanvas(left_frame)
        self.hbar = tb.Scrollbar(left_frame, orient=HORIZONTAL, command=self.timeline_canvas.xview)
        self.timeline_canvas.configure(xscrollcommand=self.hbar.set)
        self.timeline_canvas.pack(side=TOP, fill=X, expand=False)
        self.hbar.pack(side=TOP, fill=X)

        # preview area
        right_frame = tb.Frame(mid)
        right_frame.pack(side=TOP, fill=BOTH, expand=True)
        tb.Label(right_frame, text="Preview", font=("Segoe UI", 11, "bold")).pack(anchor='nw')
        self.preview_label = tb.Label(right_frame, text="Chưa có preview", anchor=CENTER)
        self.preview_label.pack(fill=BOTH, expand=True, padx=6, pady=6)

        # status bar
        self.status = tb.Label(root, text="Sẵn sàng", bootstyle="secondary")
        self.status.pack(side=BOTTOM, fill=X)

        # playback control
        bottom = tb.Frame(root, padding=6)
        bottom.pack(side=BOTTOM, fill=X)
        tb.Button(bottom, text="Dừng preview", bootstyle=SECONDARY, command=self.stop_preview).pack(side=LEFT, padx=6)

        # internal state
        self.preview_running = False
        self.preview_thread = None

    def add_video_to_timeline(self):
        path = filedialog.askopenfilename(title="Chọn video", filetypes=[("Video files", "*.mp4 *.mov *.avi *.mkv")])
        if not path:
            return
        # compute insert position from playhead
        insert_sec = self.timeline_canvas.playhead_x / PIXELS_PER_SECOND if hasattr(self.timeline_canvas, 'playhead_x') else 0
        self.timeline_canvas.add_block_from_file(path, insert_seconds=insert_sec)
        self.status.config(text=f"Đã thêm {os.path.basename(path)} vào timeline")

    def add_random_sample(self):
        # for demo: try add any mp4 under assets/
        folder = 'assets'
        candidates = []
        if os.path.exists(folder):
            for f in os.listdir(folder):
                if f.lower().endswith(('.mp4', '.mov', '.mkv')):
                    candidates.append(os.path.join(folder, f))
        if not candidates:
            messagebox.showwarning('Không có sample', 'Thư mục assets/ không có video mẫu (mp4)')
            return
        path = random.choice(candidates)
        self.timeline_canvas.add_block_from_file(path, insert_seconds=0)
        self.status.config(text=f"Đã thêm sample {os.path.basename(path)}")

    def preview_timeline(self):
        seq = self.timeline_canvas.get_timeline_sequence()
        if not seq:
            messagebox.showwarning('Empty', 'Timeline rỗng!')
            return
        clips = []
        for left, b in seq:
            try:
                clip = VideoFileClip(b.source_path)
                sub = clip.subclipped(b.src_start, b.src_start + b.duration)
                clips.append(sub)
            except Exception as e:
                print('Preview subclip error', e)
        if not clips:
            messagebox.showwarning('Lỗi', 'Không thể tạo clip preview ' + b.source_path)
            return

        try:
            final = concatenate_videoclips(clips, method='compose')
        except Exception as e:
            messagebox.showwarning('Lỗi', f'Không thể ghép clip cho preview: {e}')
            return

        # Xuất ra file mp4 tạm
        tmpfile = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
        tmp_path = tmpfile.name
        tmpfile.close()

        def render_preview():
            try:
                self.status.config(text="Đang render preview...")
                final.write_videofile(tmp_path, codec='libx264', audio=False, fps=24, verbose=False, logger=None)
                self.status.config(text="Preview sẵn sàng")
                # Phát bằng tkvideo
                player = tkvideo(tmp_path, self.preview_label, loop=1, size=(640, 360))
                player.play()
                self.preview_player = player
                self.preview_file = tmp_path
            except Exception as e:
                messagebox.showerror("Lỗi preview", str(e))
            finally:
                try: final.close()
                except: pass
                for c in clips:
                    try: c.close()
                    except: pass

        threading.Thread(target=render_preview, daemon=True).start()

    def stop_preview(self):
        # tkvideo chạy loop trong Tkinter → chỉ cần clear image để "stop"
        self.preview_label.configure(image='', text="Preview dừng")
        self.preview_label.image = None
        if hasattr(self, "preview_player"):
            del self.preview_player
        if hasattr(self, "preview_file"):
            try: os.remove(self.preview_file)
            except: pass
        self.status.config(text="Preview dừng")

    def export_timeline(self):
        seq = self.timeline_canvas.get_timeline_sequence()
        if not seq:
            messagebox.showwarning('Empty', 'Timeline rỗng!')
            return
        # choose output path
        out = filedialog.asksaveasfilename(title='Lưu video xuất', defaultextension='.mp4', filetypes=[('MP4','*.mp4')])
        if not out:
            return
        # assemble clips
        clips = []
        total_duration = 0
        for left, b in seq:
            try:
                clip = VideoFileClip(b.source_path).subclip(b.src_start, b.src_start + b.duration)
                clips.append(clip)
                total_duration += b.duration
            except Exception as e:
                messagebox.showwarning('Lỗi', f'Không thể mở {b.source_path}: {e}')
                # close opened
                for c in clips:
                    try: c.close()
                    except: pass
                return
        # concatenate and export on background thread
        def render_thread():
            try:
                self.status.config(text='Đang ghép và render...')
                final = concatenate_videoclips(clips, method='compose')
                # resize to preset
                preset = self.presets.get(self.preset_var.get(), None)
                if preset:
                    final = final.resize(newsize=preset)
                final.write_videofile(out, codec='libx264', audio_codec='aac')
                messagebox.showinfo('Hoàn tất', f'Đã xuất video: {out}')
            except Exception as e:
                messagebox.showerror('Lỗi render', str(e))
            finally:
                self.status.config(text='Sẵn sàng')
                try:
                    final.close()
                except:
                    pass
                for c in clips:
                    try: c.close()
                    except: pass
        threading.Thread(target=render_thread, daemon=True).start()


if __name__ == '__main__':
    root = tb.Window(themename='superhero')
    app = VideoEditorApp(root)
    root.mainloop()
