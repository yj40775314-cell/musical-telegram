# 라즈베리파이 기반 멀티모달 비전 인식 및 oneM2M 마인크래프트 디지털 트윈 제어 시스템

한신대학교 자율지능IoT시스템 기말고사 프로젝트 소스코드 저장소입니다.  
**라즈베리파이 엣지 AIoT 디바이스(MediaPipe 비전 인식)** → **oneM2M IoT 서버(Mobius / Mosquitto MQTT) 및 리소스 브라우저** → **마인크래프트 가상 환경(Spigot + RaspberryJuice / `mcpi`)**을 실시간으로 연동하여 비접촉으로 가상 공간을 제어하는 디지털 트윈 시스템을 구현했습니다.

---

## 1. 폴더 구성

```text
aiot-minecraft-digital-twin/
├── README.md
├── .gitignore
├── requirements.txt
├── edge_device/
│   ├── conf.js                # nCube-Thyme oneM2M 설정 파일 (AE/Container/Subscription 통일)
│   ├── facial_recognition.py  # MediaPipe(손 제스처·jawOpen·사물) + 기존 감정 모델 + 키보드 폴백 송신기
│   └── my_model.h5            # 기존 7종 감정 분류 모델
└── minecraft_receiver/
    └── Section 5. 디지털 트윈 구현-표정인식 AIoT 디바이스를 활용한 Minecraft 제어.py
```

---

## 2. 전체 시스템 흐름 및 포트 구성

```text
[라즈베리파이 AIoT 디바이스]
  웹캠 / 키보드 폴백 -> MediaPipe(제스처·표정·사물) + my_model.h5
  -> oneM2M HTTP POST (m2m:cin) -> /Mobius/AIDLab-Test/facial_recognition
                 │
                 ▼
[윈도우 PC IoT 서버]
  Mobius IN-CSE (HTTP 7579) <--> oneM2M 리소스 브라우저
  └─ sub_facial 구독 알림 -> Mosquitto MQTT 브로커 (1883)
                 │
                 ▼
[윈도우 PC 마인크래프트 수신 제어기]
  Section 5 수신기 (MQTT Subscribe /oneM2M/req/Mobius2/SAIDLab-Test/json)
  -> 정수 좌표(int) 변환 · 쿨다운 · 모드 전환 -> RaspberryJuice (4711) -> 마인크래프트 월드
```

- **Mobius HTTP**: 포트 `7579` (`CSEBase: Mobius`, `CSE-ID: /Mobius2`)
- **Mosquitto MQTT**: 포트 `1883` (`listener 1883 0.0.0.0`, `allow_anonymous true`)
- **Minecraft (RaspberryJuice)**: 포트 `4711`
- **oneM2M 리소스**: `AE = AIDLab-Test` (`SAIDLab-Test`), `CNT = facial_recognition`, `SUB = sub_facial`

---

## 3. 비전 인식 이벤트 – 마인크래프트 제어 매핑

| 구분 | 적용 모드 | 이벤트 (`con`) | 마인크래프트 동작 |
| --- | --- | --- | --- |
| 모드 전환 | 전체 공통 | `Victory` | `GESTURE` ↔ `OBJECT` 모드 전환 및 채팅 출력 |
| 손 제스처 | `GESTURE` | `Open_Palm` | 플레이어 전방 3×3 돌벽 생성 (`STONE`, `id=1`) |
| 손 제스처 | `GESTURE` | `Closed_Fist` | 플레이어 전방 3×3 블록 제거 (`AIR`, `id=0`) |
| 손 제스처 | `GESTURE` | `Thumb_Up` | 플레이어 상단 점프 이동 (`y + 5`) |
| 얼굴 표정 | 전체 공통 | `jawOpen` | 플레이어 전방 횃불 설치 (`TORCH`, `id=50`) |
| 기존 감정 | 전체 공통 | `Angry`, `Disgusted`, `Fearful`, `Happy`, `Neutral`, `Sad`, `Surprise` | 플레이어 머리 위(`y + 2`) 감정별 블록 설치 |
| 사물 인식 | `OBJECT` | `cup` | 플레이어 전방 물 블록 생성 (`WATER_STATIONARY`, `id=9`) |
| 사물 인식 | `OBJECT` | `book` | 플레이어 전방 책장 블록 생성 (`BOOKSHELF`, `id=47`) |
| 사물 인식 | `OBJECT` | `apple` / `banana` | 플레이어 전방 케이크 블록 생성 (`CAKE`, `id=92`) |

---

## 4. 설치 및 실행 방법

### 1) 패키지 설치
```bash
pip install -r requirements.txt
```

### 2) 서버 실행 (윈도우 PC)
1. `MySQL` 및 `Mosquitto (1883)` 서비스 실행
2. Mobius 서버 실행 (`node mobius.js`, 포트 `7579`)
3. Spigot + RaspberryJuice 서버 실행 (포트 `4711`) 및 마인크래프트 플레이어 접속

### 3) 마인크래프트 수신 제어기 실행 (윈도우 PC)
```bash
python "minecraft_receiver/Section 5. 디지털 트윈 구현-표정인식 AIoT 디바이스를 활용한 Minecraft 제어.py"
```

### 4) 비전 인식 송신기 실행 (라즈베리파이 / PC)
```bash
# 웹캠 장치 인덱스 확인
python edge_device/facial_recognition.py --probe-cameras

# 웹캠 실시간 인식 실행 (라즈베리파이에서 윈도우 PC로 전송 시 --host <윈도우PC_IPv4> 지정)
python edge_device/facial_recognition.py --host 127.0.0.1 --camera 0

# 웹캠 미연결 / 빠른 검증용 콘솔 키보드 폴백 모드
python edge_device/facial_recognition.py --host 127.0.0.1 --test
```

### 키보드 테스트 단축키 (OpenCV 창 / `--test` 콘솔 공통)
- `v`: `Victory` (모드 전환)
- `1`: `Open_Palm` / `2`: `Closed_Fist` / `3`: `Thumb_Up` / `4`: `jawOpen`
- `5`: `cup` / `6`: `book` / `7`: `apple` / `8`: `banana`
- `9`: `Happy` / `0`: `Angry` / `q`: 종료
