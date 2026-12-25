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
      this.bottomInset = 126,
      this.needsGrant = false});
  final String title, facts;
  final double bottomInset;
  final int? level;
  final int maximum;
  final bool editable, needsGrant;

  @override
  State<IntelligenceSlider> createState() => _IntelligenceSliderState();
}

class _IntelligenceSliderState extends State<IntelligenceSlider> {
  late double position = (widget.level ?? 1).toDouble();
  int get preview => position.round();
  bool dragging = false;
  String warning = '';

  void _preview(double value) {
    if (preview != value.round()) HapticFeedback.selectionClick();
    setState(() {
      position = value;
      warning = '';
    });
  }

  void _commit(double value) {
    if (!widget.editable) return;
    final level = value.round();
    setState(() {
      dragging = false;
      if (level > widget.maximum) {
        warning = '当前授权最高可选 L${widget.maximum}';
        position = (widget.level ?? 1).toDouble();
      } else {
        warning = '';
        position = level.toDouble();
      }
    });
    if (level <= widget.maximum && (level != widget.level || widget.needsGrant)) {
      Navigator.of(context).pop(level);
    }
  }

  // Match EnterpriseIntelligencePicker.vue. A thumb occupies one of six
  // segments; the track between the first and last centres spans five.
  static const fills = [0xfff3dc85, 0xffbf8e10, 0xffbf8e10, 0xffc0392b, 0xff75bcea, 0xff0d47a1];

  @override
  Widget build(BuildContext context) {
    final dark = Theme.of(context).brightness == Brightness.dark;
    final muted = Color(dark ? 0xffb6bfce : 0xff374151);
    final accent = Color(dark ? 0xff82b4ff : 0xff0d47a1);
    final border = Color(dark ? 0x20ffffff : 0xffdde1e9);
    final reduced = MediaQuery.disableAnimationsOf(context);
    final duration = Duration(milliseconds: reduced ? 0 : 260);
    final fill = Color(fills[preview - 1]);
    final status = !widget.editable
        ? '当前账号仅可查看'
        : warning.isNotEmpty
            ? warning
            : preview > widget.maximum
                ? '当前授权最高可选 L${widget.maximum}'
                : '';
    return Dialog(
      alignment: Alignment.bottomCenter,
      insetPadding: EdgeInsets.fromLTRB(
          16, 16, 16, widget.bottomInset.clamp(16.0, MediaQuery.sizeOf(context).height * .46)),
      constraints: const BoxConstraints(maxWidth: 322),
      backgroundColor: Color(dark ? 0xff1b1e23 : 0xffffffff),
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: BorderSide(color: border)),
      child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(17, 17, 17, 6),
          child:
              Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(
                padding: const EdgeInsets.symmetric(horizontal: 3),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(widget.title, style: TextStyle(fontSize: 11, height: 1.5, color: muted)),
                  AnimatedSwitcher(
                      duration: Duration(milliseconds: reduced ? 0 : 100),
                      layoutBuilder: (current, previous) => Stack(
                          alignment: Alignment.topLeft,
                          children: [...previous, if (current != null) current]),
                      child: ConstrainedBox(
                          key: ValueKey(preview),
                          constraints: const BoxConstraints(minHeight: 49),
                          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                            Text(intelligenceNames[preview - 1],
                                style:
                                    const TextStyle(fontSize: 17, height: 1.5, fontWeight: FontWeight.w600)),
                            Text(_descriptions[preview - 1],
                                style: TextStyle(fontSize: 12, height: 1.5, color: muted)),
                          ]))),
                ])),
            LayoutBuilder(builder: (context, box) {
              final step = box.maxWidth / 6;
              return Stack(children: [
                TweenAnimationBuilder<double>(
                    tween: Tween(end: position),
                    duration: dragging ? Duration.zero : duration,
                    curve: const Cubic(.24, .68, .24, 1),
                    builder: (_, value, child) => SizedBox(
                        height: 34,
                        child: Stack(children: [
                          Container(
                              decoration: BoxDecoration(
                                  color: Colors.white,
                                  borderRadius: BorderRadius.circular(17),
                                  border: Border.all(color: border))),
                          ClipRRect(
                              borderRadius: BorderRadius.circular(17),
                              child: Align(
                                  alignment: Alignment.centerLeft,
                                  child: FractionallySizedBox(
                                      widthFactor: (value - .5) / 6,
                                      child: AnimatedContainer(
                                          duration: duration,
                                          decoration: BoxDecoration(
                                              gradient: LinearGradient(
                                                  colors: [fill, Color.lerp(fill, Colors.white, .29)!])))))),
                          Positioned(
                              left: step * (value - 1) + 1,
                              top: 1,
                              width: step - 2,
                              height: 32,
                              child: child!),
                        ])),
                    child: AnimatedContainer(
                        duration: duration,
                        decoration: BoxDecoration(
                            color: preview == 1 ? Color.lerp(fill, Colors.white, .46) : Colors.white,
                            borderRadius: BorderRadius.circular(16),
                            border: Border.all(color: border, width: .5),
                            boxShadow: const [
                              BoxShadow(color: Color(0x170a1432), offset: Offset(0, 2), blurRadius: 8)
                            ]))),
                Padding(
                    padding: const EdgeInsets.only(top: 34),
                    child: Row(children: [
                      for (int i = 1; i <= 6; i++)
                        Expanded(
                            child: GestureDetector(
                                behavior: HitTestBehavior.opaque,
                                onTap: widget.editable ? () => _commit(i.toDouble()) : null,
                                child: SizedBox(
                                    height: 20,
                                    child: Center(
                                        child: Text('L$i',
                                            style: TextStyle(
                                                fontSize: 11,
                                                color: i == preview ? accent : muted,
                                                fontWeight:
                                                    i == preview ? FontWeight.w700 : FontWeight.w500)))))),
                    ])),
                Positioned(
                    top: 0,
                    left: 0,
                    right: 0,
                    height: 34,
                    child: SliderTheme(
                        data: SliderTheme.of(context).copyWith(
                            trackHeight: 34,
                            trackShape: const _LevelTrack(),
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
                            value: position,
                            padding: EdgeInsets.zero,
                            semanticFormatterCallback: (v) =>
                                'L${v.round()} ${intelligenceNames[v.round() - 1]}',
                            onChangeStart: (_) => dragging = true,
                            onChanged: widget.editable ? _preview : null,
                            onChangeEnd: _commit))),
              ]);
            }),
            if (widget.facts.isNotEmpty) Text(widget.facts, style: TextStyle(fontSize: 12, color: muted)),
            ConstrainedBox(
                constraints: const BoxConstraints(minHeight: 22),
                child: Text(status, style: TextStyle(fontSize: 11, height: 1.5, color: muted))),
            if (widget.editable && (widget.level == null || widget.needsGrant) && preview <= widget.maximum)
              TextButton(onPressed: () => _commit(position), child: Text('应用 L$preview')),
          ])),
    );
  }
}

// Keep the whole capsule touchable while centering the stops under L1–L6.
class _LevelTrack extends RectangularSliderTrackShape {
  const _LevelTrack();
  @override
  Rect getPreferredRect(
      {required RenderBox parentBox,
      Offset offset = Offset.zero,
      required SliderThemeData sliderTheme,
      bool isEnabled = false,
      bool isDiscrete = false}) {
    final step = parentBox.size.width / 6;
    return Rect.fromLTWH(offset.dx + step / 2, offset.dy, step * 5, parentBox.size.height);
  }
}
