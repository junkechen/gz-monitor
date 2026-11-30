// v1.4.0 本地通知：预警系统通知（提示音可开关），前台/后台 isolate 均可调用。
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

import 'warning_engine.dart';

class NotifyService {
  static final FlutterLocalNotificationsPlugin _plugin =
      FlutterLocalNotificationsPlugin();

  // v1.5.2：再换渠道 ID——v1.5.1 的 wav 被 release 资源收缩器误删，
  // 旧渠道已创建为无声且不可改，必须用全新渠道 ID 才能带上声音
  static const _channelSound = 'gz_warn_sound3';
  static const _channelMute = 'gz_warn_mute3';
  static int _lastNotifId = 0;

  static Future<void> init() async {
    const settings = InitializationSettings(
      android: AndroidInitializationSettings('@mipmap/ic_launcher'),
    );
    await _plugin.initialize(settings: settings);
    // v1.5.2：清理历史遗留渠道（v1.4.0/v1.5.1 创建的旧渠道声音设置已固化）
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      final channels = await android?.getNotificationChannels() ?? const [];
      for (final c in channels) {
        if (c.id != _channelSound && c.id != _channelMute && c.id.startsWith('gz_warn')) {
          await android?.deleteNotificationChannel(channelId: c.id);
        }
      }
    } catch (_) {}
  }

  /// Android 13+ 运行时通知权限
  static Future<void> requestPermission() async {
    await _plugin
        .resolvePlatformSpecificImplementation<
            AndroidFlutterLocalNotificationsPlugin>()
        ?.requestNotificationsPermission();
  }

  /// 弹预警汇总通知（多条合并一条，Inbox 展开）。
  /// sound=true 走有声渠道（系统默认提示音+震动），false 走静默渠道。
  static Future<void> showWarnings(
      List<WarningItem> items, {required bool sound}) async {
    if (items.isEmpty) return;
    await init(); // 后台 isolate 每次独立初始化，前台重复初始化无副作用
    final first = items.first;
    final title = items.length == 1
        ? '${first.param}${first.type.label}预警'
        : '新增 ${items.length} 条安环预警';
    final body = '${first.entName} ${first.subname} '
        '${first.param} ${first.value}';
    final lines = items
        .take(6)
        .map((w) => '${w.subname} ${w.param} ${w.type.label} ${w.value}')
        .toList();
    final details = NotificationDetails(
      android: AndroidNotificationDetails(
        sound ? _channelSound : _channelMute,
        sound ? '安环预警（有声）' : '安环预警（静默）',
        channelDescription: '排口超标/同值/急剧变化预警',
        importance: Importance.max,
        priority: Priority.high,
        playSound: sound,
        enableVibration: sound,
        // v1.5.1：用随包 wav，避免部分机型系统默认提示音不响
        sound: sound ? const RawResourceAndroidNotificationSound('warn_sound') : null,
        onlyAlertOnce: false,
        styleInformation: InboxStyleInformation(lines),
      ),
    );
    // v1.5.1：固定 id 的通知更新默认不重播提示音；先撤旧通知再用新 id 弹，
    // 这样每条新预警都会真正响一次（通知栏仍只保留一条）。
    if (_lastNotifId != 0) {
      await _plugin.cancel(id: _lastNotifId);
    }
    final notifId = 9001 + (DateTime.now().millisecondsSinceEpoch % 100000);
    _lastNotifId = notifId;
    await _plugin.show(
        id: notifId, title: title, body: body, notificationDetails: details);
  }

  /// v1.6.0：按事件弹通知（升级有声渠道，恢复走静默渠道）。
  /// 空事件不弹——同等级持续/降级/远离限值的静默预警不打扰。
  static Future<void> showEvents(List<WarningEvent> events,
      {required bool sound}) async {
    final rising = events.where((e) => !e.recovered).toList();
    final recovered = events.where((e) => e.recovered).toList();
    if (rising.isNotEmpty) {
      await showWarnings(rising.map((e) => e.item).toList(), sound: sound);
    }
    if (recovered.isNotEmpty) {
      // 恢复提醒：静默渠道，只展示不响铃
      await showWarnings(recovered.map((e) => e.item).toList(), sound: false);
    }
  }
}
