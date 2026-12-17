# -*- coding: utf-8 -*-
"""
PC 단독 환경(웹캠 / 키보드 폴백) 비전 인식 -> oneM2M(Mobius HTTP) 송신 스크립트

- 라즈베리 파이(nCube TCP 3105, gpiozero, vcgencmd) 의존성 제거
- Mobius 로컬 서버(http://127.0.0.1:7579/Mobius/AIDLab-Test/facial_recognition)로
  oneM2M ContentInstance(m2m:cin)를 직접 전송
- 지원 이벤트:
  1) 모드 전환: Victory (GESTURE <-> OBJECT)
  2) 손 제스처 (GESTURE 모드): Open_Palm, Closed_Fist, Thumb_Up
  3) 얼굴/표정 (공통): jawOpen + 기존 감정 모델(my_model.h5) 안전 연동
  4) 사물 인식 (OBJECT 모드): cup, book, apple, banana (+ bottle, cell phone, chair)
  5) 폴백: OpenCV 창 단축키 및 웹캠 미연결/--test 콘솔 키보드 테스트 입력
"""

import argparse
import os
import sys
import time
import uuid

import requests

# 선택적 의존성: 미설치 환경에서도 --test 콘솔 폴백으로 Mobius 전송 검증 가능
try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

try:
    import mediapipe as mp
except ImportError:
    mp = None


# ========= oneM2M / Mobius 기본 설정 (PC 로컬 통일) =========
MOBIUS_HOST = "127.0.0.1"
MOBIUS_PORT = 7579
CSE_BASE = "Mobius"

AE_NAME = "AIDLab-Test"
AE_ID = f"S{AE_NAME}"
CNT_NAME = "facial_recognition"

# ========= 감지 임계값 및 쿨다운 =========
DEFAULT_COOLDOWN_SEC = 1.5
EMOTION_COOLDOWN_SEC = 3.0
JAW_OPEN_BLENDSHAPE_THRESHOLD = 0.45
JAW_OPEN_MAR_THRESHOLD = 0.065  # MediaPipe FaceMesh 폴백용 입 벌림 비율
OBJECT_SCORE_THRESHOLD = 0.45

# ========= 기존 감정 모델(my_model.h5) 라벨 매핑 =========
EMOTION_DICT = {
    0: "Angry",
    1: "Disgusted",
    2: "Fearful",
    3: "Happy",
    4: "Sad",
    5: "Surprise",
    6: "Neutral",
}

TARGET_OBJECTS = {"cup", "book", "apple", "banana", "bottle", "cell phone", "chair"}

# ========= 키보드 폴백 단축키 매핑 =========
KEYBOARD_SHORTCUTS = {
    "v": "Victory",
    "1": "Open_Palm",
    "2": "Closed_Fist",
    "3": "Thumb_Up",
    "4": "jawOpen",
    "5": "cup",
    "6": "book",
    "7": "apple",
    "8": "banana",
    "9": "Happy",
    "0": "Angry",
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _find_model_file(filename: str):
    """스크립트 폴더 또는 models/ 하위 폴더에서 모델 파일 경로 탐색."""
    candidates = [
        os.path.join(BASE_DIR, filename),
        os.path.join(BASE_DIR, "models", filename),
        os.path.join(os.getcwd(), filename),
        os.path.join(os.getcwd(), "models", filename),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


class MobiusClient:
    """oneM2M(Mobius) HTTP 리소스 생성 및 CIN 전송 클라이언트."""

    def __init__(self, host: str = MOBIUS_HOST, port: int = MOBIUS_PORT, timeout: float = 3.0):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.base_url = f"http://{self.host}:{self.port}/{CSE_BASE}"
        self.session = requests.Session()
        self._last_sent_by_event = {}
        self._last_global_sent = 0.0

    def _headers(self, ty=None):
        headers = {
            "Accept": "application/json",
            "X-M2M-RI": f"ri-{uuid.uuid4().hex[:10]}",
            "X-M2M-Origin": AE_ID,
        }
        if ty is not None:
            headers["Content-Type"] = f"application/vnd.onem2m-res+json; ty={ty}"
        return headers

    def ensure_resources(self) -> bool:
        """AE(AIDLab-Test)와 컨테이너(facial_recognition)가 없으면 자동 생성."""
        ae_payload = {
            "m2m:ae": {
                "rn": AE_NAME,
                "api": "0.2.481.2.0001.001.000111",
                "rr": True,
            }
        }
        cnt_payload = {
            "m2m:cnt": {
                "rn": CNT_NAME,
                "mbs": 16384,
            }
        }
        try:
            r_ae = self.session.post(
                self.base_url,
                headers=self._headers(ty=2),
                json=ae_payload,
                timeout=self.timeout,
            )
            if r_ae.status_code in (200, 201):
                print(f"[MOBIUS] AE 생성 완료: /{CSE_BASE}/{AE_NAME}")
            elif r_ae.status_code == 409:
                print(f"[MOBIUS] AE 확인 완료(이미 존재): /{CSE_BASE}/{AE_NAME}")
            else:
                print(f"[MOBIUS-WARN] AE 응답({r_ae.status_code}): {r_ae.text}")

            r_cnt = self.session.post(
                f"{self.base_url}/{AE_NAME}",
                headers=self._headers(ty=3),
                json=cnt_payload,
                timeout=self.timeout,
            )
            if r_cnt.status_code in (200, 201):
                print(f"[MOBIUS] Container 생성 완료: /{CSE_BASE}/{AE_NAME}/{CNT_NAME}")
            elif r_cnt.status_code == 409:
                print(f"[MOBIUS] Container 확인 완료(이미 존재): /{CSE_BASE}/{AE_NAME}/{CNT_NAME}")
            else:
                print(f"[MOBIUS-WARN] Container 응답({r_cnt.status_code}): {r_cnt.text}")
            return True
        except requests.RequestException as exc:
            print(f"[MOBIUS-ERROR] Mobius({self.base_url}) 연결 실패: {exc}")
            print("               Mobius 서버(7579)가 실행 중인지 확인하세요.")
            return False

    def send_cin(
        self,
        con_value: str,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        force: bool = False,
        source: str = "vision",
    ) -> bool:
        """중복 실행 방지 쿨다운을 적용해 oneM2M CIN(ty=4)을 전송."""
        label = str(con_value).strip()
        if not label:
            return False

        now = time.time()
        if not force:
            last_same = self._last_sent_by_event.get(label, 0.0)
            if (now - last_same) < cooldown_sec:
                return False
            if (now - self._last_global_sent) < min(0.5, cooldown_sec):
                return False

        url = f"{self.base_url}/{AE_NAME}/{CNT_NAME}"
        payload = {"m2m:cin": {"con": label}}
        try:
            res = self.session.post(
                url,
                headers=self._headers(ty=4),
                json=payload,
                timeout=self.timeout,
            )
            if res.status_code in (200, 201):
                self._last_sent_by_event[label] = now
                self._last_global_sent = now
                print(f"[SEND:{source}] con='{label}' -> {url} (HTTP {res.status_code})")
                return True
            if res.status_code == 404:
                print("[MOBIUS-WARN] 대상 컨테이너 없음(404) -> 리소스 자동 생성 후 재시도")
                if self.ensure_resources():
                    retry = self.session.post(
                        url,
                        headers=self._headers(ty=4),
                        json=payload,
                        timeout=self.timeout,
                    )
                    if retry.status_code in (200, 201):
                        self._last_sent_by_event[label] = now
                        self._last_global_sent = now
                        print(f"[SEND:{source}] con='{label}' -> {url} (재시도 성공)")
                        return True
            print(f"[SEND-ERROR] HTTP {res.status_code}: {res.text}")
        except requests.RequestException as exc:
            print(f"[SEND-ERROR] Mobius 전송 실패: {exc}")
        return False


def _classify_hand_landmarks(hand_landmarks):
    """
    MediaPipe Hands 21개 랜드마크 기반 제스처 분류 (gesture_recognizer.task 미보유 시 폴백).
    반환값: 'Victory' | 'Open_Palm' | 'Closed_Fist' | 'Thumb_Up' | None
    """
    lm = hand_landmarks.landmark

    # 검지(8), 중지(12), 약지(16), 소지(20)의 PIP(6,10,14,18) 대비 펼침 여부
    index_up = lm[8].y < lm[6].y - 0.015
    middle_up = lm[12].y < lm[10].y - 0.015
    ring_up = lm[16].y < lm[14].y - 0.015
    pinky_up = lm[20].y < lm[18].y - 0.015

    # 엄지 위쪽 세움 여부 및 손바닥 중심 대비 펼침 여부
    thumb_up_vertical = (lm[4].y < lm[3].y - 0.02) and (lm[4].y < lm[2].y - 0.03) and (lm[4].y < lm[5].y)
    palm_cx = (lm[0].x + lm[5].x + lm[9].x + lm[13].x + lm[17].x) / 5.0
    thumb_spread = abs(lm[4].x - palm_cx) > abs(lm[2].x - palm_cx) + 0.02

    # 1) Victory (검지+중지 펴고, 약지+소지 접음)
    if index_up and middle_up and (not ring_up) and (not pinky_up):
        return "Victory"

    # 2) Open_Palm (네 손가락 모두 펼침)
    if index_up and middle_up and ring_up and pinky_up:
        return "Open_Palm"

    # 3) Thumb_Up (네 손가락 접고, 엄지를 위로 세움)
    if (not index_up) and (not middle_up) and (not ring_up) and (not pinky_up) and thumb_up_vertical:
        return "Thumb_Up"

    # 4) Closed_Fist (네 손가락 접고, 엄지도 세우지 않고 펼치지 않음)
    if (not index_up) and (not middle_up) and (not ring_up) and (not pinky_up) and (not thumb_up_vertical) and (not thumb_spread):
        return "Closed_Fist"

    return None


class VisionPipeline:
    """MediaPipe(제스처·표정·사물) + 기존 감정 모델(my_model.h5) 통합 인식 파이프라인."""

    def __init__(self, enable_emotion: bool = True):
        self.enable_emotion = enable_emotion
        self.emotion_model = None
        self.face_cascade = None

        self.gesture_task = None
        self.face_task = None
        self.object_task = None

        self.mp_hands = None
        self.mp_face_mesh = None
        self.mp_draw = None

        self._init_emotion_model()
        self._init_mediapipe()

    def _init_emotion_model(self):
        if not self.enable_emotion or cv2 is None or np is None:
            return
        model_path = _find_model_file("my_model.h5")
        if not model_path:
            print("[EMOTION] my_model.h5 파일을 찾지 못해 감정 인식은 비활성화합니다.")
            return
        try:
            from tensorflow.keras.models import load_model

            self.emotion_model = load_model(model_path, compile=False)
            cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            self.face_cascade = cv2.CascadeClassifier(cascade_path)
            if self.face_cascade.empty():
                print("[EMOTION-WARN] Haar Cascade 로드 실패 -> 감정 인식 비활성화")
                self.emotion_model = None
                return
            print(f"[EMOTION] 기존 감정 모델 로드 완료: {model_path}")
        except ImportError:
            print("[EMOTION] tensorflow 미설치 -> 기존 감정 모델(my_model.h5)은 건너뛰고 MediaPipe/폴백으로 동작합니다.")
        except Exception as exc:
            print(f"[EMOTION-WARN] my_model.h5 로드 실패(무시하고 계속 진행): {exc}")
            self.emotion_model = None

    def _init_mediapipe(self):
        if mp is None:
            print("[VISION-WARN] mediapipe 미설치 -> 웹캠 화면 + 키보드 폴백(v, 1~9, 0)으로 동작합니다.")
            return

        # 1) MediaPipe Tasks 모델 탐색 (있으면 공식 Tasks API 우선 사용)
        try:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            gesture_path = _find_model_file("gesture_recognizer.task")
            if gesture_path:
                options = mp_vision.GestureRecognizerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=gesture_path),
                    num_hands=1,
                )
                self.gesture_task = mp_vision.GestureRecognizer.create_from_options(options)
                print(f"[VISION] GestureRecognizer Tasks 모델 로드 완료: {gesture_path}")

            face_path = _find_model_file("face_landmarker.task")
            if face_path:
                options = mp_vision.FaceLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=face_path),
                    output_face_blendshapes=True,
                    num_faces=1,
                )
                self.face_task = mp_vision.FaceLandmarker.create_from_options(options)
                print(f"[VISION] FaceLandmarker Tasks 모델 로드 완료: {face_path}")

            obj_path = _find_model_file("efficientdet_lite0.tflite")
            if obj_path:
                options = mp_vision.ObjectDetectorOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=obj_path),
                    score_threshold=OBJECT_SCORE_THRESHOLD,
                    max_results=3,
                )
                self.object_task = mp_vision.ObjectDetector.create_from_options(options)
                print(f"[VISION] ObjectDetector Tasks 모델 로드 완료: {obj_path}")
            else:
                print("[VISION] efficientdet_lite0.tflite 없음 -> OBJECT 모드는 키보드 폴백(5:cup, 6:book, 7:apple, 8:banana) 지원")
        except Exception as exc:
            print(f"[VISION-INFO] MediaPipe Tasks API 초기화 생략({exc}) -> Solutions 폴백 확인")

        # 2) MediaPipe Solutions 폴백 (별도 .task 파일 없이도 제스처·jawOpen 동작)
        if hasattr(mp, "solutions"):
            self.mp_draw = mp.solutions.drawing_utils
            if self.gesture_task is None:
                self.mp_hands = mp.solutions.hands.Hands(
                    static_image_mode=False,
                    max_num_hands=1,
                    min_detection_confidence=0.6,
                    min_tracking_confidence=0.5,
                )
                print("[VISION] MediaPipe Hands(Solutions) 제스처 폴백 활성화")

            if self.face_task is None:
                self.mp_face_mesh = mp.solutions.face_mesh.FaceMesh(
                    static_image_mode=False,
                    max_num_faces=1,
                    refine_landmarks=False,
                    min_detection_confidence=0.5,
                    min_tracking_confidence=0.5,
                )
                print("[VISION] MediaPipe FaceMesh(Solutions) jawOpen 폴백 활성화")
        else:
            if self.gesture_task is None:
                print("[VISION-WARN] gesture_recognizer.task 파일이 필요합니다(또는 키보드 1~3, v 사용).")
            if self.face_task is None:
                print("[VISION-WARN] face_landmarker.task 파일이 필요합니다(또는 키보드 4 사용).")

    def detect_gesture(self, frame_bgr, frame_rgb):
        """Victory / Open_Palm / Closed_Fist / Thumb_Up 감지."""
        if self.gesture_task is not None and mp is not None:
            try:
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
                result = self.gesture_task.recognize(mp_img)
                if result.gestures and result.gestures[0]:
                    name = result.gestures[0][0].category_name
                    if name in ("Victory", "Open_Palm", "Closed_Fist", "Thumb_Up"):
                        return name
            except Exception:
                pass
            return None

        if self.mp_hands is not None:
            results = self.mp_hands.process(frame_rgb)
            if results.multi_hand_landmarks:
                hand_lm = results.multi_hand_landmarks[0]
                if self.mp_draw is not None:
                    self.mp_draw.draw_landmarks(
                        frame_bgr, hand_lm, mp.solutions.hands.HAND_CONNECTIONS
                    )
                return _classify_hand_landmarks(hand_lm)
        return None

    def detect_jaw_open(self, frame_rgb) -> bool:
        """jawOpen(입 벌림) 감지."""
        if self.face_task is not None and mp is not None:
            try:
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
                result = self.face_task.detect(mp_img)
                if result.face_blendshapes:
                    for cat in result.face_blendshapes[0]:
                        if cat.category_name == "jawOpen" and cat.score >= JAW_OPEN_BLENDSHAPE_THRESHOLD:
                            return True
            except Exception:
                pass
            return False

        if self.mp_face_mesh is not None:
            results = self.mp_face_mesh.process(frame_rgb)
            if results.multi_face_landmarks:
                lm = results.multi_face_landmarks[0].landmark
                # 13: 윗입술 안쪽, 14: 아랫입술 안쪽, 10: 이마 상단, 152: 턱 하단
                mouth_gap = abs(lm[14].y - lm[13].y)
                face_height = max(abs(lm[152].y - lm[10].y), 1e-6)
                if (mouth_gap / face_height) >= JAW_OPEN_MAR_THRESHOLD:
                    return True
        return False

    def detect_object(self, frame_bgr, frame_rgb):
        """OBJECT 모드 사물 감지 (cup, book, apple, banana 등)."""
        if self.object_task is None or mp is None:
            return None
        try:
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
            result = self.object_task.detect(mp_img)
            for det in result.detections:
                if not det.categories:
                    continue
                cat = det.categories[0]
                name = str(cat.category_name).strip().lower()
                if name in TARGET_OBJECTS and cat.score >= OBJECT_SCORE_THRESHOLD:
                    bbox = det.bounding_box
                    x1, y1 = int(bbox.origin_x), int(bbox.origin_y)
                    x2, y2 = int(bbox.origin_x + bbox.width), int(bbox.origin_y + bbox.height)
                    cv2.rectangle(frame_bgr, (x1, y1), (x2, y2), (0, 200, 255), 2)
                    cv2.putText(
                        frame_bgr,
                        f"{name} ({cat.score:.2f})",
                        (x1, max(20, y1 - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.6,
                        (0, 200, 255),
                        2,
                        cv2.LINE_AA,
                    )
                    return name
        except Exception:
            pass
        return None

    def detect_emotion(self, frame_bgr):
        """기존 my_model.h5 기반 감정 인식 (인덱스 범위 초과 방어 포함)."""
        if self.emotion_model is None or self.face_cascade is None or cv2 is None or np is None:
            return None

        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        faces = self.face_cascade.detectMultiScale(gray, scaleFactor=1.3, minNeighbors=5)
        if len(faces) == 0:
            return None

        # 가장 큰 얼굴 1개 선택
        x_max, y_max, w_max, h_max = max(faces, key=lambda rect: int(rect[2]) * int(rect[3]))
        if w_max <= 0 or h_max <= 0:
            return None

        roi_gray = gray[y_max : y_max + h_max, x_max : x_max + w_max]
        if roi_gray.size == 0:
            return None

        cropped_img = cv2.resize(roi_gray, (48, 48)).astype("float32") / 255.0
        cropped_img = np.expand_dims(np.expand_dims(cropped_img, -1), 0)

        prediction = np.asarray(self.emotion_model.predict(cropped_img, verbose=0))
        if prediction.size == 0:
            return None

        maxindex = int(np.argmax(prediction))
        emotion_label = EMOTION_DICT.get(maxindex, "Neutral")

        y_top = max(0, y_max - 20)
        cv2.rectangle(frame_bgr, (int(x_max), y_top), (int(x_max + w_max), int(y_max + h_max)), (255, 0, 0), 2)
        cv2.putText(
            frame_bgr,
            f"Emotion: {emotion_label}",
            (int(x_max), max(20, y_top - 10)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        return emotion_label

    def close(self):
        for resource in (self.mp_hands, self.mp_face_mesh, self.gesture_task, self.face_task, self.object_task):
            if resource is not None and hasattr(resource, "close"):
                try:
                    resource.close()
                except Exception:
                    pass


def probe_cameras(max_index: int = 4):
    """연결된 웹캠 장치 인덱스(0..max_index-1) 점검."""
    if cv2 is None:
        print("[CAMERA] opencv-python이 설치되어 있지 않습니다.")
        return []
    found = []
    for idx in range(max_index):
        backend = cv2.CAP_DSHOW if sys.platform.startswith("win") else cv2.CAP_ANY
        cap = cv2.VideoCapture(idx, backend)
        ok = False
        if cap.isOpened():
            ret, frame = cap.read()
            ok = bool(ret and frame is not None)
        cap.release()
        status = "사용 가능" if ok else "미연결/열기 실패"
        print(f"[CAMERA] index={idx}: {status}")
        if ok:
            found.append(idx)
    return found


def run_keyboard_console_fallback(mobius: MobiusClient, cooldown_sec: float):
    """웹캠 미연결 또는 --test 옵션 시 콘솔 키보드 입력으로 동일 이벤트 전송."""
    current_mode = "GESTURE"
    print("\n================ 콘솔 키보드 테스트 폴백 모드 ================")
    print(" v : Victory (GESTURE <-> OBJECT 모드 전환)")
    print(" 1 : Open_Palm   (GESTURE: 전방 3x3 돌벽)")
    print(" 2 : Closed_Fist (GESTURE: 전방 3x3 AIR 제거)")
    print(" 3 : Thumb_Up    (GESTURE: 플레이어 점프)")
    print(" 4 : jawOpen     (공통: 전방 횃불 설치)")
    print(" 5 : cup         (OBJECT: 물 블록)")
    print(" 6 : book        (OBJECT: 책장 블록)")
    print(" 7 : apple       (OBJECT: 케이크 블록)")
    print(" 8 : banana      (OBJECT: 케이크 블록)")
    print(" 9 : Happy       (감정 블록 테스트)")
    print(" 0 : Angry       (감정 블록 테스트)")
    print(" 또는 이벤트 문자열 직접 입력 (예: Surprised, Neutral)")
    print(" q : 종료")
    print("==============================================================\n")

    while True:
        try:
            raw = input(f"[MODE={current_mode}] 입력 (v/1-9/0/이벤트명/q) > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n[EXIT] 콘솔 폴백 종료")
            break

        if not raw:
            continue
        if raw.lower() == "q":
            print("[EXIT] 콘솔 폴백 종료")
            break

        event = KEYBOARD_SHORTCUTS.get(raw.lower(), raw)
        if event.lower() == "victory":
            current_mode = "OBJECT" if current_mode == "GESTURE" else "GESTURE"
            print(f"[MODE] 로컬 표시 모드 전환 -> {current_mode}")
        mobius.send_cin(event, cooldown_sec=cooldown_sec, force=True, source="console")


def open_camera(camera_index: int):
    """Windows DirectShow 우선, 실패 시 기본 백엔드로 웹캠 열기."""
    if sys.platform.startswith("win"):
        cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)
        if cap.isOpened():
            return cap
        cap.release()
    return cv2.VideoCapture(camera_index)


def run_webcam_loop(args, mobius: MobiusClient):
    if cv2 is None:
        print("[WARN] opencv-python 미설치 -> 콘솔 키보드 폴백 모드로 전환합니다.")
        run_keyboard_console_fallback(mobius, args.cooldown)
        return

    cv2.ocl.setUseOpenCL(False)
    cap = open_camera(args.camera)
    if not cap.isOpened():
        print(f"[CAMERA-WARN] 웹캠(index={args.camera})을 열 수 없습니다.")
        print("              --camera 1 옵션이나 --probe-cameras 로 장치 인덱스를 확인하세요.")
        print("              지금은 콘솔 키보드 폴백 모드로 자동 전환합니다.")
        cap.release()
        run_keyboard_console_fallback(mobius, args.cooldown)
        return

    pipeline = VisionPipeline(enable_emotion=not args.no_emotion)
    current_mode = "GESTURE"
    emotion_enabled = not args.no_emotion
    last_event_text = "None"
    last_emotion_sent_time = 0.0

    print("[START] 웹캠 비전 송신 시작 (종료: q 또는 ESC)")
    print("[KEYS] v:Victory | 1:Open_Palm 2:Closed_Fist 3:Thumb_Up | 4:jawOpen | 5:cup 6:book 7:apple 8:banana | 9:Happy 0:Angry | e:Emotion토글")

    try:
        while True:
            ret, frame = cap.read()
            if not ret or frame is None:
                print("[CAMERA-WARN] 프레임을 읽지 못해 루프를 종료합니다.")
                break

            if not args.no_flip:
                frame = cv2.flip(frame, 1)

            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            detected_summary = []

            # 1) 손 제스처 감지 (Victory는 항상 허용, 나머지 제스처는 GESTURE 모드에서 전송)
            gesture = pipeline.detect_gesture(frame, frame_rgb)
            if gesture:
                detected_summary.append(f"Gesture:{gesture}")
                if gesture == "Victory":
                    if mobius.send_cin("Victory", cooldown_sec=args.cooldown, source="gesture"):
                        current_mode = "OBJECT" if current_mode == "GESTURE" else "GESTURE"
                        last_event_text = f"Victory -> {current_mode}"
                elif current_mode == "GESTURE":
                    if mobius.send_cin(gesture, cooldown_sec=args.cooldown, source="gesture"):
                        last_event_text = gesture

            # 2) 얼굴 표정(jawOpen) 감지 (모드 무관)
            if pipeline.detect_jaw_open(frame_rgb):
                detected_summary.append("Face:jawOpen")
                if mobius.send_cin("jawOpen", cooldown_sec=args.cooldown, source="face"):
                    last_event_text = "jawOpen"

            # 3) 사물 인식 (OBJECT 모드)
            if current_mode == "OBJECT":
                obj_label = pipeline.detect_object(frame, frame_rgb)
                if obj_label:
                    detected_summary.append(f"Obj:{obj_label}")
                    if mobius.send_cin(obj_label, cooldown_sec=args.cooldown, source="object"):
                        last_event_text = obj_label

            # 4) 기존 감정 모델(my_model.h5) 연동 (별도 쿨다운으로 제스처/사물과 충돌 방지)
            if emotion_enabled and pipeline.emotion_model is not None:
                emotion_label = pipeline.detect_emotion(frame)
                if emotion_label:
                    detected_summary.append(f"Emo:{emotion_label}")
                    now = time.time()
                    if (now - last_emotion_sent_time) >= EMOTION_COOLDOWN_SEC:
                        if mobius.send_cin(emotion_label, cooldown_sec=EMOTION_COOLDOWN_SEC, source="emotion"):
                            last_emotion_sent_time = now
                            last_event_text = f"Emotion:{emotion_label}"

            # HUD 오버레이
            hud_line1 = f"MODE: {current_mode} | Last: {last_event_text} | Emotion:{'ON' if emotion_enabled else 'OFF'}"
            hud_line2 = "Keys: [v]Mode [1]Wall [2]Air [3]Jump [4]Torch [5-8]Obj [9/0]Emo [q]Quit"
            cv2.putText(frame, hud_line1, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 120), 2, cv2.LINE_AA)
            cv2.putText(frame, hud_line2, (10, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (230, 230, 230), 1, cv2.LINE_AA)
            if detected_summary:
                cv2.putText(
                    frame,
                    " | ".join(detected_summary),
                    (10, 80),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (0, 220, 255),
                    2,
                    cv2.LINE_AA,
                )

            cv2.imshow("AIoT Vision -> Mobius -> Minecraft", frame)

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):  # q or ESC
                break
            elif key == ord("e"):
                emotion_enabled = not emotion_enabled
                print(f"[EMOTION] 감정 전송 토글 -> {'ON' if emotion_enabled else 'OFF'}")
            elif key != 255:
                ch = chr(key).lower()
                if ch in KEYBOARD_SHORTCUTS:
                    ev = KEYBOARD_SHORTCUTS[ch]
                    if ev == "Victory":
                        current_mode = "OBJECT" if current_mode == "GESTURE" else "GESTURE"
                    if mobius.send_cin(ev, cooldown_sec=args.cooldown, force=True, source="key"):
                        last_event_text = f"KEY:{ev}"
    finally:
        pipeline.close()
        cap.release()
        cv2.destroyAllWindows()


def parse_args():
    parser = argparse.ArgumentParser(description="PC 단독 웹캠 비전 인식 -> Mobius(oneM2M) 송신기")
    parser.add_argument("--host", default=MOBIUS_HOST, help="Mobius 호스트 (기본: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=MOBIUS_PORT, help="Mobius HTTP 포트 (기본: 7579)")
    parser.add_argument("--camera", type=int, default=0, help="웹캠 장치 인덱스 (기본: 0)")
    parser.add_argument("--cooldown", type=float, default=DEFAULT_COOLDOWN_SEC, help="중복 전송 방지 쿨다운(초)")
    parser.add_argument("--no-flip", action="store_true", help="좌우 반전(미러) 비활성화")
    parser.add_argument("--no-emotion", action="store_true", help="기존 my_model.h5 감정 전송 비활성화")
    parser.add_argument("--test", action="store_true", help="웹캠 없이 콘솔 키보드 테스트 폴백 모드 실행")
    parser.add_argument("--probe-cameras", action="store_true", help="연결된 웹캠 인덱스(0~3)만 점검 후 종료")
    return parser.parse_args()


def main():
    args = parse_args()

    if args.probe_cameras:
        probe_cameras(4)
        return

    mobius = MobiusClient(host=args.host, port=args.port)
    mobius.ensure_resources()

    if args.test:
        run_keyboard_console_fallback(mobius, args.cooldown)
    else:
        run_webcam_loop(args, mobius)


if __name__ == "__main__":
    main()
