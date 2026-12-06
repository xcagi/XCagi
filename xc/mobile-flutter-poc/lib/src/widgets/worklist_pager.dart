import 'package:flutter/material.dart';

class WorklistPager extends StatelessWidget {
  const WorklistPager({
    super.key,
    required this.page,
    required this.totalPages,
    required this.onPage,
  });

  final int page;
  final int totalPages;
  final ValueChanged<int>? onPage;

  @override
  Widget build(BuildContext context) {
    if (page == 1 && totalPages <= 1) return const SizedBox.shrink();
    return Wrap(
      alignment: WrapAlignment.center,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        TextButton(
          onPressed:
              onPage != null && page > 1 ? () => onPage!(page - 1) : null,
          child: const Text('上一页'),
        ),
        Text('第 $page 页'),
        TextButton(
          onPressed: onPage != null && page < totalPages
              ? () => onPage!(page + 1)
              : null,
          child: const Text('下一页'),
        ),
      ],
    );
  }
}
