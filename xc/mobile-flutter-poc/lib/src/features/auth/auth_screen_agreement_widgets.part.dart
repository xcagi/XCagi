// part 文件：登录选项与协议勾选组件。

part of 'auth_screen.dart';

class _LoginCheckbox extends StatelessWidget {
  const _LoginCheckbox({
    required this.checked,
    required this.label,
    required this.onTap,
  });

  final bool checked;
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(8),
      child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 48),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              _CheckBoxMark(checked: checked, radius: 5),
              const SizedBox(width: 6),
              Text(
                label,
                style: TextStyle(
                  color: colors.textSecondary,
                  fontSize: 13,
                  height: 1.31,
                  letterSpacing: 0,
                ),
              ),
            ],
          )),
    );
  }
}

class _AgreementRow extends StatelessWidget {
  const _AgreementRow({
    required this.agreed,
    required this.onToggle,
    required this.openExternalUrl,
  });

  final bool agreed;
  final VoidCallback onToggle;
  final ExternalUrlLauncher openExternalUrl;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 8),
      child: Wrap(
        alignment: WrapAlignment.center,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            key: const ValueKey('auth-legal-consent-checkbox'),
            onTap: onToggle,
            child: Padding(
                padding: const EdgeInsets.all(8),
                child: _CheckBoxMark(checked: agreed, radius: 8.5)),
          ),
          Text(
            '已阅读并同意 ',
            style: TextStyle(
              color: colors.textSecondary,
              fontSize: 12,
              height: 1.27,
              letterSpacing: 0,
            ),
          ),
          _AgreementLink(
            label: '服务协议',
            url: mobileTermsUrl,
            openExternalUrl: openExternalUrl,
          ),
          Text(
            ' 和 ',
            style: TextStyle(
              color: colors.textSecondary,
              fontSize: 12,
              height: 1.27,
              letterSpacing: 0,
            ),
          ),
          _AgreementLink(
            label: '隐私政策',
            url: mobilePrivacyUrl,
            openExternalUrl: openExternalUrl,
          ),
        ],
      ),
    );
  }
}

class _CheckBoxMark extends StatelessWidget {
  const _CheckBoxMark({
    required this.checked,
    required this.radius,
  });

  final bool checked;
  final double radius;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    return Container(
      width: 17,
      height: 17,
      decoration: BoxDecoration(
        color: checked ? AppTheme.brand : Colors.transparent,
        borderRadius: BorderRadius.circular(radius),
        border: checked
            ? null
            : Border.all(color: colors.textSecondary, width: 1.2),
      ),
      alignment: Alignment.center,
      child: checked
          ? const Icon(Icons.check, size: 12, color: Colors.white)
          : null,
    );
  }
}

class _AgreementLink extends StatelessWidget {
  const _AgreementLink({
    required this.label,
    required this.url,
    required this.openExternalUrl,
  });

  final String label;
  final String url;
  final ExternalUrlLauncher openExternalUrl;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: () async {
        final opened = await openExternalUrl(Uri.parse(url));
        if (!context.mounted || opened) return;
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text('无法打开$label')));
      },
      child: Text(
        label,
        style: TextStyle(
          color: colors.brand,
          fontSize: 12,
          height: 1.27,
          fontWeight: FontWeight.w500,
          letterSpacing: 0,
        ),
      ),
    );
  }
}
