part of 'auth_screen.dart';

class _AuthTextField extends StatelessWidget {
  const _AuthTextField({
    required this.controller,
    required this.hintText,
    required this.icon,
    required this.onChanged,
    this.obscureText = false,
    this.suffix,
  });

  final TextEditingController controller;
  final String hintText;
  final IconData icon;
  final bool obscureText;
  final Widget? suffix;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    final border = OutlineInputBorder(
      borderRadius: BorderRadius.circular(14),
      borderSide: BorderSide(color: colors.textPrimary.withValues(alpha: .11)),
    );
    return TextField(
      controller: controller,
      obscureText: obscureText,
      onChanged: onChanged,
      textInputAction:
          suffix == null ? TextInputAction.next : TextInputAction.done,
      autocorrect: false,
      enableSuggestions: false,
      style: TextStyle(color: colors.textPrimary, fontSize: 16),
      decoration: InputDecoration(
        hintText: hintText,
        hintStyle: TextStyle(color: colors.textSecondary, fontSize: 15),
        filled: true,
        fillColor: colors.surfaceHigh,
        prefixIcon: Icon(icon, size: 21),
        prefixIconConstraints: const BoxConstraints(minWidth: 50),
        prefixIconColor: colors.textSecondary,
        suffixIcon: suffix,
        suffixIconColor: colors.textSecondary,
        contentPadding:
            const EdgeInsets.symmetric(vertical: 17, horizontal: 16),
        enabledBorder: border,
        focusedBorder: border.copyWith(
            borderSide: BorderSide(color: colors.brand, width: 1.5)),
      ),
    );
  }
}
