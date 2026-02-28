import enum
import os
import queue
import random
import time
import json
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass

import pydantic
import pygame
import mutagen
import loguru
import tkinter as tk
from tkinter import filedialog, ttk, messagebox
from pydantic import BaseModel

SETTINGS_PATH = Path(__file__).parent / 'settings.json'


class Settings(BaseModel):
    ad_path: str = ""
    music_path: str = ""
    internal_volume: float = 0.0
    ad_interval: int = 600

    @property
    def volume(self):
        return self.internal_volume

    @volume.setter
    def volume(self, value):
        pygame.mixer.music.set_volume(value)
        self.internal_volume = value

    def save_settings(self):
        with SETTINGS_PATH.open('w') as fp:
            fp.write(self.model_dump_json(indent=4))


    @staticmethod
    def load_settings():
        with SETTINGS_PATH.open('r') as fp:
            return Settings.model_validate_json(fp.read())

    def is_all_set(self):
        return (
                self.ad_path
                and self.music_path
                and self.volume
                and self.ad_interval
        )
    def __setattr__(self, key, value):
        super().__setattr__(key, value)
        self.save_settings()

    def __del__(self):
        self.save_settings()

class TrackType(enum.Enum):
    MUSIC = enum.auto()
    AD = enum.auto()


@dataclass
class Track:
    path: Path
    type: TrackType


class PlayerState(enum.Enum):
    STOP = enum.auto()
    PAUSE = enum.auto()
    PLAY = enum.auto()


class MusicPlayer:
    def __init__(self, root, logger):
        self.logger = logger

        self.root = root
        self.root.title("Музыкальный проигрыватель с рекламой")
        self.root.geometry("600x400")

        # Инициализация pygame для воспроизведения звука
        pygame.mixer.init()
        try:
            self.settings = Settings.load_settings()
        except FileNotFoundError:
            logger.warning('settings.json not found. Creating default.')
            self.settings = Settings()
        except pydantic.ValidationError:
            logger.fatal('Settings corrupted. Delete settings.json explicitly.')

        pygame.mixer.music.set_volume(self.settings.volume)

        # Списки файлов
        self.music_files = []
        self.ad_files = []

        self.playlist = queue.Queue()

        # Переменные для хранения путей
        try:
            self.scan_music_files()
        except FileNotFoundError:
            self.settings.music_path = Path("")

        try:
            self.scan_ad_files()
        except FileNotFoundError:
            self.settings.ad_path = Path("")

        # Текущий трек и реклама
        self.current_music_index = 0
        self.current_ad_index = 0
        self.last_played_ad = ""
        self.current_track_info: mutagen.File = None

        # Статистика
        self.stats_file = "ad_stats.json"
        self.ad_stats = {}

        # Время последней рекламы
        self.last_ad_time = time.time()

        if self.settings.is_all_set():
            self.player_state = PlayerState.PLAY
        else:
            self.player_state = PlayerState.STOP

        # Флаг для отслеживания воспроизведения рекламы
        self.is_playing_ad = False
        self.is_ad_awaiting = False

        # Загрузка статистики, если файл существует
        self.load_stats()

        # Создание GUI
        self.create_widgets()

        # Запуск цикла проверки времени для рекламы
        self.check_ad_time()

        # Запуск главного цикла
        self._player_loop()

    def create_widgets(self):
        # Фреймы для организации интерфейса

        self.logger.debug('Initializing GUI...')

        top_frame = tk.Frame(self.root)
        top_frame.pack(pady=10)

        middle_frame = tk.Frame(self.root)
        middle_frame.pack(pady=10)

        bottom_frame = tk.Frame(self.root)
        bottom_frame.pack(pady=10)

        # Кнопки выбора папок
        self.music_btn = tk.Button(top_frame, text="Выбрать папку с музыкой", command=self.select_music_folder)
        self.music_btn.pack(side=tk.LEFT, padx=5)

        self.ad_btn = tk.Button(top_frame, text="Выбрать папку с рекламой", command=self.select_ad_folder)
        self.ad_btn.pack(side=tk.LEFT, padx=5)

        # Время на рекламу
        self.ad_interval_entry = tk.Entry(top_frame)
        self.ad_interval_entry.insert(0, str(self.settings.ad_interval))
        self.ad_interval_entry.pack(side=tk.LEFT, padx=15)

        self.ad_interval_btn = tk.Button(top_frame, text="Сохранить", command=self.save_ad_interval)
        self.ad_interval_btn.pack(side=tk.LEFT, padx=5)

        # Метки для отображения выбранных папок
        self.music_label = tk.Label(middle_frame, text=self.settings.music_path or "Не выбрано", wraplength=250)
        self.music_label.pack(side=tk.LEFT, padx=5)

        self.ad_label = tk.Label(middle_frame, text=self.settings.ad_path or "Не выбрано", wraplength=250)
        self.ad_label.pack(side=tk.LEFT, padx=5)

        self.ad_interval_label = tk.Label(middle_frame, text="Интервал рекламы", wraplength=250)
        self.ad_interval_label.pack(side=tk.LEFT, padx=15)

        # Кнопки управления
        self.play_btn = tk.Button(bottom_frame, text="Play", command=self.play_music)
        self.play_btn.pack(side=tk.LEFT, padx=5)

        self.pause_btn = tk.Button(bottom_frame, text="Pause", command=self.pause_music)
        self.pause_btn.pack(side=tk.LEFT, padx=5)

        self.stop_btn = tk.Button(bottom_frame, text="Stop", command=self.stop_music)
        self.stop_btn.pack(side=tk.LEFT, padx=5)

        self.next_btn = tk.Button(bottom_frame, text="Next", command=self.next_track)
        self.next_btn.pack(side=tk.LEFT, padx=5)

        self.volume = tk.Scale(bottom_frame, from_=0, to=100,
                               orient=tk.HORIZONTAL, label="Volume", command=self.set_volume)
        self.volume.set(int(self.settings.volume*100))
        self.volume.pack(side=tk.LEFT, padx=5)

        # Информация о текущем треке
        self.current_track_label = tk.Label(self.root, text="Трек: Не играет", font=('Arial', 12))
        self.current_track_label.pack(pady=5)
        self.current_track_time_label = tk.Label(self.root, text="00:00 / 00:00", font=('Arial', 12))
        self.current_track_time_label.pack(pady=5)


        # Прогресс-бар
        self.progress = ttk.Progressbar(self.root, orient=tk.HORIZONTAL, length=400, mode='determinate')
        self.progress.pack(pady=10)

        # Таймер для обновления прогресс-бара
        self.progress_update()

        # Информация о последней рекламе
        self.last_ad_label = tk.Label(self.root, text="Последняя реклама: Нет данных", font=('Arial', 10))
        self.last_ad_label.pack(pady=5)

        self.ad_timer = tk.Label(self.root, text='Реклама попадет в очередь через: Х секунд')
        self.ad_timer.pack(pady=5)


    def update_ad_timer(self, sec):
        if not isinstance(sec, str):
            sec = int(sec)
        self.ad_timer.config(text=f'Реклама попадет в очередь через: {sec} секунд')

    def save_ad_interval(self):
        try:
            ad_interval = int(self.ad_interval_entry.get())
            self.settings.ad_interval = ad_interval
            messagebox.showinfo("Успех", f"Интервал рекламы сохранен на {ad_interval} секунд ({ad_interval / 60} минут)")
            self.logger.info('Ad interval set to {}', ad_interval)
        except ValueError:
            messagebox.showwarning("Предупреждение", "Введено некорректное значение времени")

    def select_music_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.settings.music_path = folder
            self.music_label.config(text=folder)
            self.scan_music_files()
            self.logger.info('Music folder set to {}', folder)

    def select_ad_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.settings.ad_path = folder
            self.ad_label.config(text=folder)
            self.scan_ad_files()
            self.logger.info('Ad folder set to {}', folder)

    def scan_music_files(self):
        if not self.settings.music_path:
            return

        self.music_files = []
        for file in os.listdir(self.settings.music_path):
            if file.lower().endswith(('.mp3', '.wav', '.ogg', '.flac')):
                self.music_files.append(os.path.join(self.settings.music_path, file))

        if not self.music_files:
            messagebox.showwarning("Предупреждение", "В выбранной папке нет музыкальных файлов")
        else:
            random.shuffle(self.music_files)  # Перемешиваем плейлист
            self.logger.info('Music playlist shuffled.')

    def scan_ad_files(self):
        if not self.settings.ad_path:
            return

        self.ad_files = []
        for file in os.listdir(self.settings.ad_path):
            if file.lower().endswith(('.mp3', '.wav', '.ogg', '.flac')):
                self.ad_files.append(os.path.join(self.settings.ad_path, file))

        if not self.ad_files:
            messagebox.showwarning("Предупреждение", "В выбранной папке нет рекламных файлов")
        else:
            self.logger.info('Ad playlist shuffled.')

    def _add_next_track_to_playlist(self, type: TrackType):
        if type == TrackType.MUSIC:
            if self.current_music_index >= len(self.music_files):
                self.current_music_index = 0
            track = Track(self.music_files[self.current_music_index], TrackType.MUSIC)
            self.current_music_index += 1
        elif type == TrackType.AD:
            if self.current_ad_index >= len(self.ad_files):
                self.current_ad_index = 0
            track = Track(self.ad_files[self.current_ad_index], TrackType.AD)
            self.current_ad_index += 1
        else:
            raise RuntimeError('Unexpected type of track: ', type)
        self.playlist.put(track)

    def _player_loop(self):
        if self.player_state == PlayerState.PLAY:
            if not pygame.mixer.music.get_busy() and self.playlist.empty():
                self._add_next_track_to_playlist(TrackType.MUSIC)

            if not pygame.mixer.music.get_busy():
                track = self.playlist.get_nowait()
                if track.type == TrackType.AD:
                    self.handle_ad_track(track)
                elif track.type == TrackType.MUSIC:
                    self.handle_music_track(track)
                else:
                    raise RuntimeError('Unexpected type of track: ', type)

                self.logger.info('Playing {}', track)
                pygame.mixer.music.load(track.path)
                pygame.mixer.music.play()
                self.current_track_info = mutagen.File(track.path)

        self.root.after(1000, self._player_loop)

    def play_music(self):
        if not self.music_files:
            messagebox.showwarning("Предупреждение", "Не выбрана папка с музыкой или в ней нет файлов")
            return

        if self.player_state == PlayerState.PAUSE:
            pygame.mixer.music.unpause()
            self.logger.info('Unpausing music.')

        elif self.player_state == PlayerState.STOP:
            self.logger.info('Starting music.')
            self.player_state = PlayerState.PLAY

    def handle_music_track(self, track):
        self.is_playing_ad = False
        self.current_track_label.config(text=f"Трек: {os.path.basename(track.path)}")

    def pause_music(self):
        if self.player_state.PLAY:
            self.player_state = PlayerState.PAUSE
            pygame.mixer.music.pause()
            self.logger.info('Pausing music.')

    def stop_music(self):
        pygame.mixer.music.stop()
        self.player_state = PlayerState.STOP
        self.current_track_label.config(text="Трек: Не играет")
        self.logger.info('Stop music.')

    def next_track(self):
        pygame.mixer.music.stop()

    def set_volume(self, value):
        self.settings.volume = float(value) / 100
        self.logger.info('Set volume {}', float(value)/100)

    def handle_ad_track(self, track: Track):
        # Сохраняем информацию о последней рекламе
        self.last_played_ad = os.path.basename(track.path)
        self.last_ad_label.config(text=f"Последняя реклама: {self.last_played_ad}")

        # Обновляем статистику
        self.update_stats(self.last_played_ad)

        self.current_track_label.config(text=f"Реклама: {self.last_played_ad}")
        self.is_playing_ad = True
        self.is_ad_awaiting = False

        # Устанавливаем время последней рекламы
        self.last_ad_time = time.time()

        self.logger.info('Play ad {}', self.last_played_ad)

    def check_ad_time(self):
        if self.player_state == PlayerState.STOP:
            self.update_ad_timer('X')

        else:
            current_time = time.time()
            self.update_ad_timer(self.settings.ad_interval + self.last_ad_time - current_time)
            # Проверяем, прошел ли интервал с последней рекламы
            if (current_time - self.last_ad_time >= self.settings.ad_interval and
                    not self.is_playing_ad and
                    self.player_state == PlayerState.PLAY and not self.is_ad_awaiting):
                # Если играет музыка, ставим воспроизведение рекламы в очередь
                self._add_next_track_to_playlist(TrackType.AD)
                self.is_ad_awaiting = True
                self.logger.info('Waiting for music ends to play ad.')

        # Проверяем каждую секунду
        self.root.after(1000, self.check_ad_time)

    def update_stats(self, ad_name):
        # Обновляем статистику воспроизведения рекламы
        if ad_name in self.ad_stats:
            self.ad_stats[ad_name] += 1
        else:
            self.ad_stats[ad_name] = 1

        # Сохраняем статистику в файл
        self.save_stats()

    def save_stats(self):
        # Добавляем дату и время к статистике
        stats_data = {
            'last_update': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            'stats': self.ad_stats,
            'last_ad': self.last_played_ad
        }

        with open(self.stats_file, 'w') as f:
            json.dump(stats_data, f, indent=4)

    def load_stats(self):
        if os.path.exists(self.stats_file):
            try:
                with open(self.stats_file, 'r') as f:
                    data = json.load(f)
                    self.ad_stats = data.get('stats', {})
                    self.last_played_ad = data.get('last_ad', "")
                    self.last_ad_label.config(text=f"Последняя реклама: {self.last_played_ad}")
            except:
                # Если файл поврежден, создаем новую статистику
                self.ad_stats = {}
                self.last_played_ad = ""

    def update_track_timer(self, current_time, total_time):
        # accepts seconds
        current_time_str = f'{int(current_time//60):02d}:{int(current_time%60):02d}'
        total_time_str = f'{int(total_time//60):02d}:{int(total_time%60):02d}'
        self.current_track_time_label.config(text=f'{current_time_str} / {total_time_str}')

    def progress_update(self):
        if self.current_track_info:
            # Получаем текущую позицию и длину трека
            pos = pygame.mixer.music.get_pos() / 1000  # в секундах
            self.progress['maximum'] = self.current_track_info.info.length

            # Обновляем прогресс-бар
            self.progress['value'] = pos % self.progress['maximum']
            self.update_track_timer(pos, self.current_track_info.info.length)
        else:
            self.progress['value'] = 0
            self.update_track_timer(0, 0)

        # Обновляем каждые 100 мс
        self.root.after(100, self.progress_update)


def main():
    logger = loguru.logger
    logger.add('player_radio.log', retention='7 days', rotation='500 MB')
    root = tk.Tk()
    app = MusicPlayer(root, logger)
    root.mainloop()

if __name__ == "__main__":
    main()


# Сохранять в настройки путь рекламы, путь музыки, громкость, интервал рекламы