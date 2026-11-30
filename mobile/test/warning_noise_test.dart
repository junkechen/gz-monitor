// v1.6.0 预警降噪机制单测：分级 / 门控 / 状态机事件流
//
// 用户诉求：远离限值静默、同状态不重复推、升级/恢复才提醒。
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:gz_monitor_mobile/core/gz_api.dart';
import 'package:gz_monitor_mobile/core/push_service.dart';
import 'package:gz_monitor_mobile/core/warning_engine.dart';

WarningItem _mkItem(String key, WarnType type, String detail) => WarningItem(
      key: key,
      type: type,
      entName: '测试企业',
      subid: '1716',
      subname: '总排口',
      param: '氨氮',
      value: '0',
      detail: detail,
      time: DateTime(2026, 11, 30, 12, 0),
    );

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('分级函数（与桌面端 v5.93 同源）', () {
    final th = [null, 15.0]; // 氨氮上限 15
    test('远离限值 → 正常', () {
      expect(positionLevel(9.0, th), 0);
    });
    test('距限值≤5% → 关注', () {
      expect(positionLevel(14.4, th), 1);
    });
    test('超幅≤20% → 超标', () {
      expect(positionLevel(16.5, th), 2);
    });
    test('超幅>20% → 严重', () {
      expect(positionLevel(19.0, th), 3);
    });
    test('双限参数下限', () {
      final ph = [6.0, 9.0];
      expect(positionLevel(5.8, ph), 2);
      expect(positionLevel(4.5, ph), 3);
      expect(positionLevel(8.8, ph), 1);
    });
    test('marginToLimit 无限值 → 999', () {
      expect(marginToLimit(100.0, [null, null]), 999);
    });
  });

  group('ingest 状态机事件流', () {
    late WarningEngine engine;
    setUp(() async {
      SharedPreferences.setMockInitialValues({});
      engine = WarningEngine();
      await engine.load();
    });

    List<OutletGroup> groups(double ammonia) => [
          OutletGroup(
            subid: '1716',
            subname: '总排口',
            subtypeText: '废水',
            datetime: '2026-11-30 12:00:00',
            status: '正常',
            entName: '测试企业',
            itemCodes: const {'311'},
            params: [
              OutletParam(
                code: '311',
                name: '氨氮(mg/L)',
                value: '$ammonia',
                std: '15',
                isExceed: false,
              ),
            ],
          ),
        ];

    test('远离限值急变 → 静默（items 记录但无事件）', () {
      engine.ingest(groups(2.0)); // 建立基准值
      final fresh = engine.ingest(groups(3.5)); // +75% 急变，远离限值
      expect(fresh, isNotEmpty); // 预警页可见（静默标注）
      expect(engine.lastEvents, isEmpty); // 不产生通知/推送事件
    });

    test('外推越限急变 → 升级事件', () {
      engine.ingest(groups(3.0));
      engine.ingest(groups(9.1)); // 外推 15.2 > 15
      expect(engine.lastEvents, hasLength(1));
      expect(engine.lastEvents.first.recovered, isFalse);
      expect(engine.lastEvents.first.level, greaterThanOrEqualTo(1));
    });

    test('同等级持续 → 无事件（不重复推送）', () {
      engine.ingest(groups(19.0)); // 严重超标 → 事件
      expect(engine.lastEvents, isNotEmpty);
      engine.lastEvents.clear();
      engine.ingest(groups(19.5)); // 仍然严重（同等级 3）→ 无事件
      expect(engine.lastEvents, isEmpty);
    });

    test('恢复正常 → 恢复事件', () {
      engine.ingest(groups(19.0));
      engine.lastEvents.clear();
      engine.ingest(groups(5.0)); // 恢复
      expect(engine.lastEvents, hasLength(1));
      expect(engine.lastEvents.first.recovered, isTrue);
      expect(engine.lastEvents.first.item.detail, contains('已恢复'));
    });

    test('等级升级（橙→红）→ 再次事件', () {
      engine.ingest(groups(16.0)); // 超幅 6.7% → 橙
      engine.lastEvents.clear();
      engine.ingest(groups(19.0)); // 超幅 26.7% → 红
      expect(engine.lastEvents, hasLength(1));
      expect(engine.lastEvents.first.level, 3);
    });

    test('降级不恢复 → 无事件', () {
      engine.ingest(groups(19.0)); // 红
      engine.lastEvents.clear();
      engine.ingest(groups(16.0)); // 降为橙（仍超标）→ 不打扰
      expect(engine.lastEvents, isEmpty);
    });

    test('接近限值（纯位置缓爬，无急变）→ 关注事件', () {
      engine.ingest(groups(12.0));
      engine.lastEvents.clear();
      engine.ingest(groups(14.5)); // 变化20.8%<30%不触发急变；距限值3.3%≤5%
      expect(engine.lastEvents, hasLength(1));
      expect(engine.lastEvents.first.level, 1);
      expect(engine.lastEvents.first.item.type, WarnType.approach);
    });

    test('外推越限但位置分级为 0 → 等级提升至关注并产生事件', () {
      engine.ingest(groups(3.0));
      engine.lastEvents.clear();
      engine.ingest(groups(9.1)); // 外推 15.2>15；当前距限值 39%
      expect(engine.lastEvents, hasLength(1));
      expect(engine.lastEvents.first.level, 1);
      expect(engine.lastEvents.first.item.type, WarnType.rapidRise);
    });

    test('状态跨重启持久化（pushLevel 随 _obs 序列化）', () async {
      engine.ingest(groups(19.0)); // 严重
      await Future.delayed(Duration.zero); // 等 _persist 落盘

      final engine2 = WarningEngine();
      await engine2.load();
      engine2.ingest(groups(19.2)); // 仍然严重 → 不应再发事件
      expect(engine2.lastEvents, isEmpty);
    });
  });

  group('事件排版', () {
    test('formatEventsText 升级+恢复合并', () {
      final events = [
        WarningEvent(
          item: _mkItem('k1', WarnType.exceed, '严重：超过限值 15.0'),
          prevLevel: 0,
          level: 3,
          recovered: false,
        ),
        WarningEvent(
          item: _mkItem('k2', WarnType.exceed, '已恢复正常（当前 5.0）'),
          prevLevel: 2,
          level: 0,
          recovered: true,
        ),
      ];
      final text = formatEventsText(events);
      expect(text, contains('【严重·超标】'));
      expect(text, contains('已恢复正常'));
      expect(text, contains('────────────'));
    });
  });
}
