import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

const intelligenceNames = ['辅助智能', '执行智能', '工作智能', '自治智能', '进化智能', '经营智能'];
const _descriptions = ['对话、分析与建议', '执行明确的任务，并主动建议下一步', '完成多步骤工作', '持续承担职责', '基于经验改进', '分析与推进经营目标'];

class IntelligenceSlider extends StatefulWidget {
  const IntelligenceSlider(
      {super.key,
      required this.title,
      required this.level,
      required this.maximum,
      required this.editable,
      this.facts = '',
      this.needsGrant = false});
  final String title, facts;
  final int? level;
  final int maximum;
  final bool editable, needsGrant;

  @override
  State<IntelligenceSlider> createState() => _IntelligenceSliderState();
}

class _IntelligenceSliderState extends State<IntelligenceSlider> {
  late int preview = widget.level ?? 1;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final color = [
      const Color(0xfff3dc85),
      const Color(0xffbf8e10),
      const Color(0xffbf8e10),
      colors.error,
      const Color(0xff75bcea),
      colors.primary
    ][preview - 1];
    final allowed = widget.editable && preview <= widget.maximum;
    return SafeArea(
        child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 18),
            child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(children: [
                    Expanded(child: Text(widget.title, style: theme.textTheme.labelLarge)),
                    IconButton(
                        tooltip: '关闭',
                        onPressed: () => Navigator.pop(context),
                        icon: const Icon(Icons.close_rounded))
                  ]),
                  Text('L$preview · ${intelligenceNames[preview - 1]}',
                      style: theme.textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700)),
                  const SizedBox(height: 6),
                  Text(_descriptions[preview - 1], style: theme.textTheme.bodyMedium),
                  const SizedBox(height: 12),
                  LayoutBuilder(builder: (context, box) {
                    final step = box.maxWidth / 6;
                    return Stack(alignment: Alignment.centerLeft, children: [
                      Container(
                          height: 34,
                          decoration: BoxDecoration(
                              color: colors.surfaceContainerHighest,
                              borderRadius: BorderRadius.circular(20))),
                      Container(
                          width: step * (preview - .5),
                          height: 34,
                          decoration: BoxDecoration(
                              borderRadius: const BorderRadius.horizontal(left: Radius.circular(20)),
                              gradient:
                                  LinearGradient(colors: [color, Color.lerp(color, Colors.white, .29)!]))),
                      Positioned(
                          left: step * (preview - 1) + 1,
                          child: Material(
                              elevation: 2,
                              shape: const StadiumBorder(),
                              color: Colors.white,
                              child: SizedBox(
                                  width: step - 2,
                                  height: 32,
                                  child: const Icon(Icons.drag_indicator_rounded,
                                      color: Colors.black54, size: 18)))),
                      SliderTheme(
                          data: SliderTheme.of(context).copyWith(
                              trackHeight: 48,
                              activeTrackColor: Colors.transparent,
                              inactiveTrackColor: Colors.transparent,
                              disabledActiveTrackColor: Colors.transparent,
                              disabledInactiveTrackColor: Colors.transparent,
                              thumbShape: SliderComponentShape.noThumb,
                              overlayShape: SliderComponentShape.noOverlay,
                              tickMarkShape: SliderTickMarkShape.noTickMark),
                          child: Slider(
                              min: 1,
                              max: 6,
                              divisions: 5,
                              value: preview.toDouble(),
                              padding: EdgeInsets.symmetric(horizontal: step / 2),
                              semanticFormatterCallback: (v) =>
                                  'L${v.round()} ${intelligenceNames[v.round() - 1]}',
                              onChanged: !widget.editable
                                  ? null
                                  : (v) {
                                      if (preview == v.round()) return;
                                      HapticFeedback.selectionClick();
                                      setState(() => preview = v.round());
                                    })),
                    ]);
                  }),
                  Row(children: [
                    for (int i = 1; i <= 6; i++)
                      Expanded(
                          child: Text('L$i',
                              textAlign: TextAlign.center,
                              style: theme.textTheme.labelLarge?.copyWith(
                                  color: i > widget.maximum
                                      ? colors.outline
                                      : i == preview
                                          ? colors.primary
                                          : colors.onSurfaceVariant,
                                  fontWeight: i == preview ? FontWeight.bold : FontWeight.normal)))
                  ]),
                  const SizedBox(height: 18),
                  if (widget.facts.isNotEmpty) Text(widget.facts),
                  if (!widget.editable)
                    const Text('当前账号仅可查看')
                  else if (!allowed)
                    Text('当前授权最高可选 L${widget.maximum}')
                  else
                    SizedBox(
                        width: double.infinity,
                        child: FilledButton(
                            onPressed: preview == widget.level && !widget.needsGrant
                                ? null
                                : () => Navigator.pop(context, preview),
                            child: Text(preview == widget.level
                                ? (widget.needsGrant ? '授权 L$preview' : '当前选择 L$preview')
                                : '切换至 L$preview'))),
                ])));
  }
}
