# -*- coding: utf-8 -*-
"""
PC 단독 환경: Mobius(7579) + MQTT(1883) -> Minecraft(RaspberryJuice 4711, mcpi) 통합 수신 제어기

[동작 사양]
1. 모드 전환 (Victory):
   - GESTURE <-> OBJECT 모드 전환 및 마인크래프트 채팅 출력
2. 손 제스처 (GESTURE 모드):
   - Open_Palm   : 플레이어 전방 3x3 돌벽 생성 (STONE)
   - Closed_Fist : 플레이어 전방 3x3 블록 제거 (AIR)
   - Thumb_Up    : 플레이어 상단 점프 이동
3. 얼굴 / 표정 (공통):
   - jawOpen     : 플레이어 전방 횃불(TORCH) 설치
   - 기존 감정 라벨(Angry, Disgusted, Fearful, Happy, Neutral, Sad, Surprise/Surprised) 안전 유지·연동
4. 사물 인식 (OBJECT 모드):
   - cup -> 물 블록, book -> 책장 블록, apple/banana -> 케이크 블록 등 전방 생성
5. 안정성 및 테스트 폴백:
   - 모든 블록/이동 좌표는 반드시 int 변환
   - mcpi.block 모듈은 mc_block 별칭으로 보호(덮어쓰기 방지)
   - 중복 실행 방지 쿨다운 적용
   - --test-local 옵션으로 MQTT 없이 키보드 입력만으로 mcpi 동작 즉시 검증 가능
"""

import argparse
import json
import math
import time
import uuid

import paho.mqtt.client as mqtt
import requests
from mcpi import block as mc_block
from mcpi.connection import RequestError
from mcpi.minecraft import Minecraft


# ========= PC 로컬 서버 주소 및 포트 설정 (통일) =========
MOBIUS_HOST = "127.0.0.1"
HTTP_PORT = 7579
CSE_BASE = "Mobius"
CSE_ID = "Mobius2"

MQTT_HOST = "127.0.0.1"
MQTT_PORT = 1883

MC_HOST = "127.0.0.1"
MC_PORT = 4711

AE_NAME = "AIDLab-Test"
AE_ID = f"S{AE_NAME}"
CLIENT_ID = "mcpi_vision_receiver"

CNT_NAME = "facial_recognition"
SUB_RN = "sub_facial"

# ========= 동작 파라미터 및 쿨다운 =========
ACTION_COOLDOWN_SEC = 1.2
WALL_DISTANCE = 3   # Open_Palm / Closed_Fist 3x3 작업 거리(전방)
ITEM_DISTANCE = 2   # jawOpen 횃불 및 OBJECT 사물 블록 배치 거리(전방)
JUMP_HEIGHT = 5     # Thumb_Up 점프 높이

# mcpi.block 모듈에는 CAKE 상수가 없으므로 Minecraft Legacy ID 92 사용
CAKE_BLOCK_ID = 92

# ========= 기존 감정 -> 블록 매핑 (대소문자 구분 없이 안전 조회) =========
EMOTION_BLOCKS = {
    "angry": ("Angry", 213, 0),         # Magma Block
    "disgusted": ("Disgusted", 31, 1),  # Tall Grass
    "fearful": ("Fearful", 40, 0),      # Red Mushroom
    "happy": ("Happy", 38, 5),          # Orange Tulip
    "neutral": ("Neutral", 2, 0),       # Grass
    "sad": ("Sad", 79, 0),              # Ice
    "surprised": ("Surprised", 91, 0),  # Jack o'Lantern
    "surprise": ("Surprise", 91, 0),    # Jack o'Lantern
}

# ========= 사물(OBJECT 모드) -> 블록 매핑 =========
OBJECT_BLOCKS = {
    "cup": ("Water", mc_block.WATER_STATIONARY.id, 0),
    "book": ("Bookshelf", mc_block.BOOKSHELF.id, 0),
    "apple": ("Cake", CAKE_BLOCK_ID, 0),
    "banana": ("Cake", CAKE_BLOCK_ID, 0),
    "bottle": ("Glass", mc_block.GLASS.id, 0),
    "cell phone": ("Iron Block", mc_block.IRON_BLOCK.id, 0),
    "chair": ("Wood Planks", mc_block.WOOD_PLANKS.id, 0),
}

LOCAL_TEST_SHORTCUTS = {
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


def _to_int_coords(x, y, z):
    """소수점 좌표로 인한 블록 변경 무시 오류를 막기 위해 항상 정수(int)로 변환."""
    return int(math.floor(float(x))), int(math.floor(float(y))), int(math.floor(float(z)))


class MinecraftVisionController:
    """수신된 비전/감정 이벤트를 마인크래프트 월드로 반영하는 제어기."""

    def __init__(self, mc: Minecraft, cooldown_sec: float = ACTION_COOLDOWN_SEC):
        self.mc = mc
        self.cooldown_sec = cooldown_sec
        self.mode = "GESTURE"  # 초기 모드: GESTURE (Victory로 OBJECT와 전환)
        self._last_action_time = {}

    def _check_cooldown(self, key: str, force: bool = False) -> bool:
        if force:
            return True
        now = time.time()
        last = self._last_action_time.get(key, 0.0)
        if (now - last) < self.cooldown_sec:
            print(f"[COOLDOWN] '{key}' 중복 실행 방지 ({now - last:.2f}s < {self.cooldown_sec}s)")
            return False
        self._last_action_time[key] = now
        return True

    def _get_player_pos_and_forward(self):
        """
        플레이어의 정수 타일 좌표(px, py, pz)와 전방 단위 벡터(fx, fz), entity_id 반환.
        기본 플레이어 바인딩 실패 시 첫 번째 접속자 엔티티로 폴백.
        """
        entity_id = None
        try:
            pos = self.mc.player.getTilePos()
            px, py, pz = _to_int_coords(pos.x, pos.y, pos.z)
        except Exception:
            ids_csv = self.mc.conn.sendReceive(b"world.getPlayerIds")
            if isinstance(ids_csv, bytes):
                ids_csv = ids_csv.decode("utf-8", errors="ignore")
            ids = [int(x) for x in str(ids_csv).split("|") if x.strip().isdigit()]
            if not ids:
                ids = [int(x) for x in str(ids_csv).split(",") if x.strip().isdigit()]
            if not ids:
                raise RequestError("접속 중인 마인크래프트 플레이어가 없습니다.")
            entity_id = ids[0]
            pos = self.mc.entity.getTilePos(entity_id)
            px, py, pz = _to_int_coords(pos.x, pos.y, pos.z)

        # 플레이어가 바라보는 수평 방향을 4방위(±X / ±Z)로 스냅
        fx, fz = 0, 1
        try:
            direction = (
                self.mc.entity.getDirection(entity_id)
                if entity_id is not None
                else self.mc.player.getDirection()
            )
            if abs(direction.x) >= abs(direction.z):
                fx = 1 if direction.x >= 0 else -1
                fz = 0
            else:
                fx = 0
                fz = 1 if direction.z >= 0 else -1
        except Exception:
            fx, fz = 0, 1

        return entity_id, px, py, pz, int(fx), int(fz)

    def _set_front_3x3(self, block_id: int, block_data: int, action_name: str):
        _, px, py, pz, fx, fz = self._get_player_pos_and_forward()
        # 전방 중심 좌표 + 시선에 수직인 가로 방향 벡터 (rx, rz) = (-fz, fx)
        cx = int(px + fx * WALL_DISTANCE)
        cy = int(py)
        cz = int(pz + fz * WALL_DISTANCE)
        rx, rz = int(-fz), int(fx)

        x1, y1, z1 = int(cx - rx), int(cy), int(cz - rz)
        x2, y2, z2 = int(cx + rx), int(cy + 2), int(cz + rz)

        self.mc.setBlocks(x1, y1, z1, x2, y2, z2, int(block_id), int(block_data))
        msg = f"[{self.mode}] {action_name} -> ({x1},{y1},{z1})~({x2},{y2},{z2})"
        self.mc.postToChat(msg)
        print(f"[MC] {msg}")

    def _jump_player(self):
        entity_id, px, py, pz, _, _ = self._get_player_pos_and_forward()
        target_x, target_y, target_z = int(px), int(py + JUMP_HEIGHT), int(pz)
        if entity_id is not None:
            self.mc.entity.setTilePos(entity_id, target_x, target_y, target_z)
        else:
            self.mc.player.setTilePos(target_x, target_y, target_z)
        msg = f"[{self.mode}] Thumb_Up -> Jump (+{JUMP_HEIGHT}) to ({target_x},{target_y},{target_z})"
        self.mc.postToChat(msg)
        print(f"[MC] {msg}")

    def _place_front_block(self, block_id: int, block_data: int, tag: str, label: str):
        _, px, py, pz, fx, fz = self._get_player_pos_and_forward()
        bx = int(px + fx * ITEM_DISTANCE)
        by = int(py)
        bz = int(pz + fz * ITEM_DISTANCE)
        self.mc.setBlock(bx, by, bz, int(block_id), int(block_data))
        msg = f"[{tag}] {label} -> setBlock({bx},{by},{bz}, id={block_id})"
        self.mc.postToChat(msg)
        print(f"[MC] {msg}")

    def _place_emotion_block(self, display_name: str, block_id: int, block_data: int):
        _, px, py, pz, _, _ = self._get_player_pos_and_forward()
        bx, by, bz = int(px), int(py + 2), int(pz)
        self.mc.setBlock(bx, by, bz, int(block_id), int(block_data))
        msg = f"[EMOTION] {display_name} -> setBlock({bx},{by},{bz}, id={block_id})"
        self.mc.postToChat(msg)
        print(f"[MC] {msg}")

    def handle_event(self, raw_content, force: bool = False):
        """수신된 CIN con 문자열(또는 JSON 문자열)을 파싱해 동작 실행."""
        label = extract_event_label(raw_content)
        if not label:
            return

        norm = label.strip().lower()
        print(f"[EVENT] received='{label}' (mode={self.mode})")

        try:
            # 1) 모드 전환 (Victory) — 어떤 모드에서든 동작
            if norm == "victory":
                if not self._check_cooldown("victory", force=force):
                    return
                self.mode = "OBJECT" if self.mode == "GESTURE" else "GESTURE"
                msg = f"[MODE] Switched to {self.mode} mode"
                self.mc.postToChat(msg)
                print(f"[MC] {msg}")
                return

            # 2) 얼굴/표정: jawOpen — 전방 횃불 설치 (모드 무관)
            if norm == "jawopen":
                if not self._check_cooldown("jawopen", force=force):
                    return
                self._place_front_block(mc_block.TORCH.id, 0, "FACE", "jawOpen (TORCH)")
                return

            # 3) 손 제스처 (GESTURE 모드 전용)
            if norm in ("open_palm", "closed_fist", "thumb_up"):
                if self.mode != "GESTURE":
                    print(f"[SKIP] 현재 {self.mode} 모드라 제스처('{label}') 무시 (Victory로 전환)")
                    return
                if not self._check_cooldown(norm, force=force):
                    return
                if norm == "open_palm":
                    self._set_front_3x3(mc_block.STONE.id, 0, "Open_Palm (3x3 STONE)")
                elif norm == "closed_fist":
                    self._set_front_3x3(mc_block.AIR.id, 0, "Closed_Fist (3x3 AIR)")
                elif norm == "thumb_up":
                    self._jump_player()
                return

            # 4) 사물 인식 (OBJECT 모드 전용)
            if norm in OBJECT_BLOCKS:
                if self.mode != "OBJECT":
                    print(f"[SKIP] 현재 {self.mode} 모드라 사물('{label}') 무시 (Victory로 전환)")
                    return
                if not self._check_cooldown(f"obj:{norm}", force=force):
                    return
                block_name, bid, bdata = OBJECT_BLOCKS[norm]
                self._place_front_block(bid, bdata, "OBJECT", f"{norm} -> {block_name}")
                return

            # 5) 기존 감정 모델(my_model.h5) 라벨 연동 (공통)
            if norm in EMOTION_BLOCKS:
                if not self._check_cooldown(f"emo:{norm}", force=force):
                    return
                display_name, bid, bdata = EMOTION_BLOCKS[norm]
                self._place_emotion_block(display_name, bid, bdata)
                return

            print(f"[INFO] 매핑되지 않은 이벤트 무시: '{label}'")
        except Exception as exc:
            print(f"[MC-ERROR] 마인크래프트 제어 실패: {exc}")


def extract_event_label(raw_content) -> str:
    """문자열 또는 JSON 형식의 con 필드에서 이벤트 라벨 추출."""
    if raw_content is None:
        return ""
    if isinstance(raw_content, dict):
        for key in ("label", "event", "gesture", "object", "emotion", "con"):
            if key in raw_content and raw_content[key]:
                return str(raw_content[key]).strip()
        return ""

    text = str(raw_content).strip()
    if not text:
        return ""
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
            return extract_event_label(parsed)
        except json.JSONDecodeError:
            return text
    return text


def _onem2m_headers(ty=None):
    headers = {
        "Accept": "application/json",
        "X-M2M-RI": f"ri-{uuid.uuid4().hex[:10]}",
        "X-M2M-Origin": AE_ID,
    }
    if ty is not None:
        headers["Content-Type"] = f"application/vnd.onem2m-res+json; ty={ty}"
    return headers


def ensure_mobius_resources_and_subscription():
    """
    Mobius 로컬 서버(127.0.0.1:7579)에 AE/컨테이너/구독을 순서대로 점검·생성.
    기존 구독이 예전 원격 IP(59.10.2.16 등)를 가리키지 않도록 409 시 삭제 후 재생성한다.
    """
    base_url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}"

    # 1) AE 보장
    ae_payload = {
        "m2m:ae": {
            "rn": AE_NAME,
            "api": "0.2.481.2.0001.001.000111",
            "rr": True,
        }
    }
    res_ae = requests.post(base_url, headers=_onem2m_headers(ty=2), json=ae_payload, timeout=5)
    if res_ae.status_code in (200, 201):
        print(f"[AE] 생성 완료: /{CSE_BASE}/{AE_NAME}")
    elif res_ae.status_code == 409:
        print(f"[AE] 확인 완료(이미 존재): /{CSE_BASE}/{AE_NAME}")
    else:
        print(f"[AE-WARN] {res_ae.status_code} {res_ae.text}")

    # 2) Container 보장
    cnt_url = f"{base_url}/{AE_NAME}"
    cnt_payload = {"m2m:cnt": {"rn": CNT_NAME, "mbs": 16384}}
    res_cnt = requests.post(cnt_url, headers=_onem2m_headers(ty=3), json=cnt_payload, timeout=5)
    if res_cnt.status_code in (200, 201):
        print(f"[CNT] 생성 완료: /{CSE_BASE}/{AE_NAME}/{CNT_NAME}")
    elif res_cnt.status_code == 409:
        print(f"[CNT] 확인 완료(이미 존재): /{CSE_BASE}/{AE_NAME}/{CNT_NAME}")
    else:
        print(f"[CNT-WARN] {res_cnt.status_code} {res_cnt.text}")

    # 3) Subscription 보장 (nu를 로컬 127.0.0.1로 강제 동기화)
    sub_parent_url = f"{base_url}/{AE_NAME}/{CNT_NAME}"
    nu_uri = f"mqtt://{MQTT_HOST}/{AE_ID}?ct=json"
    sub_payload = {
        "m2m:sub": {
            "rn": SUB_RN,
            "enc": {"net": [3]},  # CIN 생성 알림
            "nu": [nu_uri],
            "exc": 0,
        }
    }

    res_sub = requests.post(sub_parent_url, headers=_onem2m_headers(ty=23), json=sub_payload, timeout=5)
    if res_sub.status_code == 409:
        requests.delete(f"{sub_parent_url}/{SUB_RN}", headers=_onem2m_headers(), timeout=5)
        res_sub = requests.post(sub_parent_url, headers=_onem2m_headers(ty=23), json=sub_payload, timeout=5)

    if res_sub.status_code in (200, 201):
        print(f"[SUB] 구독 준비 완료: {sub_parent_url}/{SUB_RN} -> nu={nu_uri}")
    else:
        print(f"[SUB-ERROR] {res_sub.status_code} {res_sub.text}")


def create_mqtt_client(client_id: str):
    """paho-mqtt 1.x(1.6.1 등) 및 2.x 모두 호환되는 클라이언트 생성."""
    if hasattr(mqtt, "CallbackAPIVersion"):
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    return mqtt.Client(client_id=client_id, clean_session=True)


def run_local_keyboard_test(controller: MinecraftVisionController):
    """Mobius/MQTT 없이 mcpi 동작만 단독 검증하는 키보드 테스트 폴백."""
    print("\n=========== 마인크래프트 로컬 단독 테스트 모드 (--test-local) ===========")
    print(" v:Victory | 1:Open_Palm 2:Closed_Fist 3:Thumb_Up | 4:jawOpen")
    print(" 5:cup 6:book 7:apple 8:banana | 9:Happy 0:Angry | q:종료")
    print("=========================================================================\n")
    while True:
        try:
            raw = input(f"[MODE={controller.mode}] 테스트 입력 > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not raw:
            continue
        if raw.lower() == "q":
            break
        event = LOCAL_TEST_SHORTCUTS.get(raw.lower(), raw)
        controller.handle_event(event, force=True)


def parse_args():
    parser = argparse.ArgumentParser(description="Mobius MQTT -> Minecraft(mcpi) 수신 제어기")
    parser.add_argument("--cooldown", type=float, default=ACTION_COOLDOWN_SEC, help="중복 실행 방지 쿨다운(초)")
    parser.add_argument("--test-local", action="store_true", help="MQTT 없이 키보드 입력으로 mcpi 제어 직접 검증")
    return parser.parse_args()


def main():
    args = parse_args()

    # 1) Minecraft(RaspberryJuice) 연결
    try:
        mc = Minecraft.create(MC_HOST, MC_PORT)
        mc.postToChat(f"[AIoT] Connected to {MC_HOST}:{MC_PORT} (Mode: GESTURE)")
        print(f"[MC] 마인크래프트 연결 완료: {MC_HOST}:{MC_PORT}")
    except Exception as exc:
        print(f"[MC-ERROR] 마인크래프트({MC_HOST}:{MC_PORT}) 연결 실패: {exc}")
        print("           Spigot 서버와 RaspberryJuice 플러그인(포트 4711)이 실행 중인지 확인하세요.")
        return

    controller = MinecraftVisionController(mc, cooldown_sec=args.cooldown)

    if args.test_local:
        run_local_keyboard_test(controller)
        return

    # 2) Mobius AE / Container / Subscription 자동 점검
    try:
        ensure_mobius_resources_and_subscription()
    except requests.RequestException as exc:
        print(f"[MOBIUS-ERROR] Mobius({MOBIUS_HOST}:{HTTP_PORT}) 연결 실패: {exc}")
        print("               Mobius 서버(7579)를 먼저 실행하세요.")
        return

    # 3) MQTT 브로커 연결 및 oneM2M 알림 토픽 구독
    req_topic = f"/oneM2M/req/{CSE_ID}/{AE_ID}/json"
    req_topic_wild = f"/oneM2M/req/{CSE_ID}/{AE_ID}/#"
    resp_topic = f"/oneM2M/resp/{CSE_ID}/{AE_ID}/json"

    def on_connect(client, userdata, flags, rc, *extra):
        rc_val = getattr(rc, "value", rc)
        if rc_val == 0:
            client.subscribe([(req_topic, 0), (req_topic_wild, 0)])
            print(f"[MQTT] 브로커 연결 완료: {MQTT_HOST}:{MQTT_PORT}")
            print(f"[MQTT] 구독 토픽: {req_topic} (및 {req_topic_wild})")
            try:
                mc.postToChat("[AIoT] MQTT Ready - Waiting for Vision Events...")
            except Exception:
                pass
        else:
            print(f"[MQTT-ERROR] 브로커 연결 실패 (rc={rc})")

    def on_message(client, userdata, msg):
        try:
            raw_text = msg.payload.decode("utf-8", errors="ignore")
            payload = json.loads(raw_text)

            # oneM2M notification 응답(ACK) 전송으로 Mobius 재시도 경고 방지
            rqi = payload.get("rqi")
            if rqi:
                ack = json.dumps({"rsc": 2000, "rqi": rqi, "to": "", "fr": AE_ID})
                client.publish(resp_topic, ack, qos=0)

            sgn = payload.get("pc", {}).get("m2m:sgn", {})
            if sgn.get("vrq") or sgn.get("sud"):
                print("[NOTI] 구독 확인(vrq/sud) 메시지 수신")
                return

            cin = sgn.get("nev", {}).get("rep", {}).get("m2m:cin")
            if not cin:
                return

            con = cin.get("con")
            print(f"[NOTI] topic={msg.topic} con={con}")
            controller.handle_event(con)
        except Exception as exc:
            print(f"[PARSE-ERROR] {exc}")

    client = create_mqtt_client(CLIENT_ID)
    client.on_connect = on_connect
    client.on_message = on_message

    try:
        client.connect(MQTT_HOST, MQTT_PORT, 60)
    except Exception as exc:
        print(f"[MQTT-ERROR] Mosquitto 브로커({MQTT_HOST}:{MQTT_PORT}) 연결 실패: {exc}")
        return

    print("[RUN] 알림 수신 대기 중... (종료: Ctrl+C)")
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\n[EXIT] 수신 제어기 종료")
        client.disconnect()


if __name__ == "__main__":
    main()
