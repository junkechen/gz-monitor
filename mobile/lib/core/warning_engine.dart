// 预警引擎：移植桌面端三类预警规则（阈值上下限 / 同值检测 / 急剧变化）
// 输入实时数据分组，输出并维护预警列表；状态可持久化（SharedPreferences）
import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import 'constants.dart';
import 'gz_api.dart';

enum WarnType { exceed, sameValue, rapidRise, rapidDrop, approach }

extension WarnTypeX on WarnType {
  String get label {
    switch (this) {
      case WarnType.exceed:
        return '超标';
      case WarnType.sameValue:
        return '同值';
      case WarnType.rapidRise:
        return '急剧上升';
      case WarnType.rapidDrop:
        return '急剧下降';
      case WarnType.approach:
        return '接近限值';
    }
  }
}

/// v1.6.0 预警等级（与桌面端 v5.93 同源）：
/// 0=正常(静默) 1=关注(黄色) 2=超标(橙色) 3=严重(红色)
const kLevelNames = ['正常', '关注', '超标', '严重'];

/// 值距最近限值的相对余量（0=贴着限值，无限值=999）
double marginToLimit(double v, List<double?> th) {
  final lower = th[0], upper = th[1];
  final m = <double>[];
  if (upper != null && upper > 0) m.add((upper - v) / upper < 0 ? 0 : (upper - v) / upper);
  if (lower != null && lower != 0) {
    final d = (v - lower) / lower.abs();
    m.add(d < 0 ? 0 : d);
  }
  if (m.isEmpty) return 999;
  var min = m[0];
  for (final x in m.skip(1)) {
    if (x < min) min = x;
  }
  return min;
}

/// 位置分级：未超限不报；距限值≤5% 关注；超限按幅度 2/3 级
int positionLevel(double v, List<double?> th) {
  final lower = th[0], upper = th[1];
  if (upper != null && upper > 0 && v > upper) {
    return (v - upper) / upper > 0.20 ? 3 : 2;
  }
  if (lower != null && lower != 0 && v < lower) {
    return (lower - v) / lower.abs() > 0.20 ? 3 : 2;
  }
  return marginToLimit(v, th) <= 0.05 ? 1 : 0;
}

/// 预警事件（v1.6.0）：仅等级升级或恢复正常时产生，驱动通知与微信推送。
/// 同等级持续、降级、远离限值的静默预警不产生事件——显著减少无效消息。
class WarningEvent {
  final WarningItem item; // 展示内容（恢复事件 detail 以「已恢复」开头）
  final int prevLevel;
  final int level; // 0=恢复，1/2/3=新等级
  final bool recovered;
  WarningEvent({
    required this.item,
    required this.prevLevel,
    required this.level,
    required this.recovered,
  });
}

class WarningItem {
  final String key; // 去重键 type|subid|code
  final WarnType type;
  final String entName;
  final String subid;
  final String subname;
  final String param; // 参数名
  final String value; // 当前值
  final String detail; // 附加说明
  final DateTime time;
  WarningItem({
    required this.key,
    required this.type,
    required this.entName,
    required this.subid,
    required this.subname,
    required this.param,
    required this.value,
    required this.detail,
    required this.time,
  });

  Map<String, dynamic> toJson() => {
        'key': key,
        'type': type.index,
        'ent': entName,
        'subid': subid,
        'subname': subname,
        'param': param,
        'value': value,
        'detail': detail,
        'time': time.millisecondsSinceEpoch,
      };

  static WarningItem fromJson(Map<String, dynamic> j) => WarningItem(
        key: j['key'] as String,
        type: WarnType.values[j['type'] as int],
        entName: (j['ent'] ?? '') as String,
        subid: (j['subid'] ?? '') as String,
        subname: (j['subname'] ?? '') as String,
        param: (j['param'] ?? '') as String,
        value: (j['value'] ?? '') as String,
        detail: (j['detail'] ?? '') as String,
        time: DateTime.fromMillisecondsSinceEpoch(j['time'] as int),
      );
}

/// v1.3.0：参数名归一化（与桌面端 v5.90 _norm_param_name 对齐）。
///
/// 实时接口 C0001_ITEM_NAME 带单位后缀且大小写不一（实测：「氨氮(mg/L)」
/// 「PH」「化学需氧量(mg/L)」「非甲烷总烃(mg/m3)」「碳氢化合物(总烃)(mg/m3)」），
/// 而 kWarnThresholds / kSameValueMinutes / kRapidChangePct 均为无单位键
/// （「氨氮」「pH值」「非甲烷总烃」…）。旧版直接用原始名查表，全部不命中 →
/// 本地阈值/同值/急变三类检测全部跳过（2026-11-28 冠洲氨氮持续上升
/// 无主动提醒的根因，与桌面端同源）。
///
/// 归一化策略：优先用监测项代码反查 kCodeToName（最可靠，code 已经
/// _normIdCode 规整数值格式）；无映射时剥离「(」起的单位后缀并去空白。
String normParamName(String code, String rawName) {
  if (code.isNotEmpty) {
    final byCode = codeName(code);
    if (byCode != null) return byCode;
  }
  final stripped = rawName.replaceAll(RegExp(r'\s*\(.*$'), '').trim();
  if (stripped.isNotEmpty) return stripped;
  return rawName.isNotEmpty ? rawName : code;
}

class _Obs {
  double? lastValue;
  DateTime? sameSince; // 同值起始时刻
  DateTime? lastRapidWarn; // 急变预警上次触发时刻
  int pushLevel = 0; // v1.6.0：上次推送等级（状态机，防重复推送）
}

class WarningEngine {
  final List<WarningItem> items = []; // 历史记录（新在前）
  final Set<String> _active = {}; // 当前处于预警状态的去重键
  final Map<String, _Obs> _obs = {};
  int changeSerial = 0; // 每次新增预警自增，驱动角标动画

  /// v1.6.0：本轮产生的事件（升级+恢复）。通知与微信推送只发这些；
  /// 空列表=本轮静默（同等级持续/降级/远离限值）。
  final List<WarningEvent> lastEvents = [];

  /// v1.4.0：自定义阈值覆盖（键=归一化参数名，值=[下限, 上限]）。
  /// 由 WarnConfig.customThresholds 注入；命中覆盖默认 kWarnThresholds。
  Map<String, List<double?>> customThresholds = {};

  int get activeCount => _active.length;

  static const _prefItems = 'warn_items_v1';
  static const _prefObs = 'warn_obs_v1';

  Future<void> load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_prefItems);
      if (raw != null) {
        final list = (jsonDecode(raw) as List)
            .whereType<Map>()
            .map((m) => WarningItem.fromJson(Map<String, dynamic>.from(m)))
            .toList();
        items
          ..clear()
          ..addAll(list);
      }
      final obsRaw = prefs.getString(_prefObs);
      if (obsRaw != null) {
        final m = jsonDecode(obsRaw) as Map<String, dynamic>;
        _obs.clear();
        m.forEach((k, v) {
          final o = _Obs();
          o.lastValue = (v['v'] as num?)?.toDouble();
          if (v['s'] != null) {
            o.sameSince = DateTime.fromMillisecondsSinceEpoch(v['s'] as int);
          }
          if (v['r'] != null) {
            o.lastRapidWarn =
                DateTime.fromMillisecondsSinceEpoch(v['r'] as int);
          }
          o.pushLevel = (v['pl'] as num?)?.toInt() ?? 0;
          _obs[k] = o;
        });
        // 恢复同值/超标激活态（急变不跨重启恢复，避免旧数据误报）
        for (final it in items) {
          if (it.type == WarnType.exceed || it.type == WarnType.sameValue) {
            _active.add(it.key);
          }
        }
      }
    } catch (_) {}
  }

  Future<void> _persist() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_prefItems,
          jsonEncode(items.take(300).map((e) => e.toJson()).toList()));
      final obs = <String, dynamic>{};
      _obs.forEach((k, o) {
        obs[k] = {
          'v': o.lastValue,
          's': o.sameSince?.millisecondsSinceEpoch,
          'r': o.lastRapidWarn?.millisecondsSinceEpoch,
          'pl': o.pushLevel,
        };
      });
      await prefs.setString(_prefObs, jsonEncode(obs));
    } catch (_) {}
  }

  void clearAll() {
    items.clear();
    _active.clear();
    _obs.clear();
    changeSerial++;
    _persist();
  }

  void _add(WarningItem it) {
    _active.add(it.key);
    items.insert(0, it);
    if (items.length > 300) items.removeRange(300, items.length);
    changeSerial++;
  }

  /// 摄入一次实时数据，返回本次新增的预警（含静默项，仅供预警页展示）。
  /// v1.6.0：通知与微信推送只看 [lastEvents]（升级/恢复事件）。
  List<WarningItem> ingest(List<OutletGroup> groups, {DateTime? now}) {
    final t = now ?? DateTime.now();
    final added = <WarningItem>[];
    lastEvents.clear();
    final seenKeys = <String>{};

    for (final g in groups) {
      for (final p in g.params) {
        final v = double.tryParse(p.value ?? '');
        if (v == null || v == -9999) continue;
        final keyBase = '${g.subid}|${p.code}';
        seenKeys.add(keyBase);
        // v1.3.0：归一化后再查阈值/同值/急变配置——实时名带单位后缀
        // （氨氮(mg/L)、PH…），直接用原名查表全部不命中，检测被静默跳过
        final name = normParamName(p.code, p.name);
        final th = customThresholds.containsKey(name)
            ? customThresholds[name]
            : kWarnThresholds[name];
        final o = _obs.putIfAbsent(keyBase, _Obs.new);

        // ══ 位置分级（与桌面端 v5.93 同源）═════════════════════════════
        // 0=正常(静默) 1=关注(距限值≤5%) 2=超标 3=严重；服务端超标标记至少橙色
        int level = th != null ? positionLevel(v, th) : 0;
        if (p.isExceed && level < 2) level = 2;
        final margin = th != null ? marginToLimit(v, th) : 999.0;
        // 本参数本轮新生成的非静默 item（升级事件的展示素材）
        final freshForParam = <WarningItem>[];

        // 1) 超标预警（level≥2；自定义覆盖优先，v1.4.0）
        final exceedKey = 'exceed|$keyBase';
        if (level >= 2) {
          final lim = th != null &&
                  ((th[0] != null && v < th[0]!) ||
                      (th[1] != null && v > th[1]!))
              ? (th[0] != null && v < th[0]!
                  ? '低于下限 ${th[0]}'
                  : '${kLevelNames[level]}：超过限值 ${th[1]}')
              : '服务端超标标记';
          if (!_active.contains(exceedKey)) {
            _add(WarningItem(
              key: exceedKey,
              type: WarnType.exceed,
              entName: g.entName,
              subid: g.subid,
              subname: g.subname,
              param: name,
              value: v.toString(),
              detail: lim,
              time: t,
            ));
            freshForParam.add(items.first);
            added.add(items.first);
          }
        } else {
          _active.remove(exceedKey);
        }

        // 2) 同值检测（阈值内的参数才参与）
        //    v1.6.0 门控：仅当接近限值（余量≤10%）或已超限时才值得报警；
        //    远离限值的同值（低负荷平稳期等）静默记录，不打扰。
        final sameMin = kSameValueMinutes[name];
        if (sameMin != null) {
          if (o.lastValue != null && o.lastValue == v) {
            o.sameSince ??= t;
            final hold = t.difference(o.sameSince!).inMinutes;
            final sameKey = 'same|$keyBase';
            if (hold >= sameMin && !_active.contains(sameKey)) {
              final muted = level < 1 && margin > 0.10;
              _add(WarningItem(
                key: sameKey,
                type: WarnType.sameValue,
                entName: g.entName,
                subid: g.subid,
                subname: g.subname,
                param: name,
                value: v.toString(),
                detail: '连续 $hold 分钟保持 $v'
                    '${muted ? '（远离限值，已静默）' : ''}',
                time: t,
              ));
              added.add(items.first);
              if (!muted) {
                freshForParam.add(items.first);
                // 趋势/同值成立即视为「关注」级：位置分级可能仍为 0
                //（如急变外推将越限但当前值尚远），状态机需感知升级
                if (level < 1) level = 1;
              }
            }
          } else {
            o.sameSince = t;
            _active.remove('same|$keyBase');
          }
        }

        // 3) 急剧变化（相对上一个采样值）
        //    v1.6.0 门控：线性外推一步将越限，或当前已接近限值（≤15%）才报；
        //    远离限值的正常波动（含下降远离上限）静默记录。
        final pct = kRapidChangePct[name];
        if (pct != null) {
          final prev = o.lastValue;
          if (prev != null && prev != 0 && prev != v) {
            final chg = (v - prev).abs() / prev.abs() * 100;
            final rapidKey = '${v > prev ? 'rapid-up' : 'rapid-down'}|$keyBase';
            final dedupOk = o.lastRapidWarn == null ||
                t.difference(o.lastRapidWarn!).inMinutes >= kRapidDedupeMinutes;
            if (chg >= pct && dedupOk && !_active.contains(rapidKey)) {
              final projected = v + (v - prev);
              var overProjected = false;
              if (th != null) {
                final hi = th[1], lo = th[0];
                overProjected = (hi != null && hi > 0 && projected > hi) ||
                    (lo != null && lo != 0 && projected < lo);
              }
              final near = margin <= 0.15;
              o.lastRapidWarn = t; // 触发即冷却，静默项同样冷却防刷屏
              final muted = !(overProjected || near);
              _add(WarningItem(
                key: rapidKey,
                type: v > prev ? WarnType.rapidRise : WarnType.rapidDrop,
                entName: g.entName,
                subid: g.subid,
                subname: g.subname,
                param: name,
                value: v.toString(),
                detail: '${chg.toStringAsFixed(0)}%（$prev → $v），'
                    '阈值 $pct%${muted ? '（远离限值，已静默）' : ''}',
                time: t,
              ));
              added.add(items.first);
              if (!muted) {
                freshForParam.add(items.first);
                // 趋势明确指向越限：等级至少提升至「关注」
                if (level < 1) level = 1;
              }
            }
          }
        }

        // 更新采样值
        o.lastValue = v;

        // ══ 状态机：仅升级/恢复产生事件（通知+微信推送的唯一样源） ══════
        final prevLvl = o.pushLevel;
        if (level > prevLvl) {
          WarningItem? ev;
          if (level >= 2) {
            // 超标升级：优先复用本轮新增的超标 item；持续超标加重则新构造
            ev = freshForParam.isNotEmpty
                ? freshForParam.first
                : WarningItem(
                    key: 'exceed|$keyBase',
                    type: WarnType.exceed,
                    entName: g.entName,
                    subid: g.subid,
                    subname: g.subname,
                    param: name,
                    value: v.toString(),
                    detail: '${kLevelNames[level]}：等级由'
                        '「${kLevelNames[prevLvl]}」升至'
                        '「${kLevelNames[level]}」',
                    time: t,
                  );
          } else if (freshForParam.isNotEmpty) {
            // 进入关注：由同值/急变触发，用对应 item
            ev = freshForParam.first;
          } else {
            // 纯位置变化：值爬到限值 5% 内，趋势平缓
            ev = WarningItem(
              key: 'approach|$keyBase',
              type: WarnType.approach,
              entName: g.entName,
              subid: g.subid,
              subname: g.subname,
              param: name,
              value: v.toString(),
              detail: '距限值仅 ${(margin * 100).toStringAsFixed(1)}%，'
                  '请关注趋势',
              time: t,
            );
            _add(ev);
            added.add(ev);
          }
          lastEvents.add(WarningEvent(
              item: ev, prevLevel: prevLvl, level: level, recovered: false));
        } else if (level == 0 && prevLvl > 0) {
          // 恢复正常：发一条简短恢复提醒
          final rec = WarningItem(
            key: 'recovered|$keyBase',
            type: WarnType.exceed,
            entName: g.entName,
            subid: g.subid,
            subname: g.subname,
            param: name,
            value: v.toString(),
            detail: '已恢复正常（距限值 ${(margin * 100).toStringAsFixed(0)}%）',
            time: t,
          );
          lastEvents.add(WarningEvent(
              item: rec, prevLevel: prevLvl, level: 0, recovered: true));
        }
        o.pushLevel = level;
      }
    }

    // 清理已消失参数的激活态
    _active.removeWhere((k) {
      final parts = k.split('|');
      if (parts.length < 3) return false;
      final subid = parts[1], code = parts[2];
      return !groups.any((g) =>
          g.subid == subid && g.params.any((p) => p.code == code));
    });

    if (added.isNotEmpty || lastEvents.isNotEmpty) _persist();
    return added;
  }
}

// OutletGroup 的 entName 字段在 gz_api.dart 中定义；此处仅引用。
