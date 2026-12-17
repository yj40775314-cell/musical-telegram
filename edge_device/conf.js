/**
 * nCube-Thyme oneM2M 설정 파일 (Raspberry Pi Edge Device -> Windows PC Mobius)
 * - AE / Container / Subscription 이름을 facial_recognition.py 및 Section 5 수신기와 통일
 */
var conf = {};
var cse = {};
var ae = {};
var cnt_arr = [];
var sub_arr = [];
var acp = {};

conf.useprotocol = 'http'; // 'http' or 'mqtt'

// 윈도우 PC Mobius 서버 주소 (같은 Wi-Fi/핫스팟 환경에서 윈도우 PC IPv4로 설정, 단독 테스트 시 '127.0.0.1')
cse.host        = '192.168.0.6';
cse.port        = '7579';
cse.name        = 'Mobius';
cse.id          = '/Mobius2';
cse.mqttport    = '1883';
cse.wsport      = '7577';

// AE 설정 (facial_recognition.py 및 Section 5 수신기와 통일)
ae.name         = 'AIDLab-Test';
ae.id           = 'S' + ae.name;
ae.parent       = '/' + cse.name;
ae.appid        = '0.2.481.2.0001.001.000111';
ae.port         = '9727';
ae.bodytype     = 'json';
ae.tasport      = '3105';

// Container 설정
cnt_arr[0] = {};
cnt_arr[0].parent = '/' + cse.name + '/' + ae.name;
cnt_arr[0].name   = 'facial_recognition';

// Subscription 설정
sub_arr[0] = {};
sub_arr[0].parent = '/' + cse.name + '/' + ae.name + '/' + cnt_arr[0].name;
sub_arr[0].name   = 'sub_facial';
sub_arr[0].nu     = 'mqtt://' + cse.host + '/' + ae.id + '?ct=' + ae.bodytype;

acp.parent = '/' + cse.name + '/' + ae.name;
acp.name   = 'acp-' + ae.name;
acp.id     = ae.id;

conf.usesecure  = 'disable';
conf.cse        = cse;
conf.ae         = ae;
conf.cnt        = cnt_arr;
conf.sub        = sub_arr;
conf.acp        = acp;

module.exports = conf;
