from django import forms
from django.core.exceptions import ValidationError
from api_tokens.models import UserWBToken


class UserWbAPITokenForm(forms.Form):
    api_token_wb = forms.CharField(label='WB API токен',
                                help_text='Введите API токен с правами на чтение на все категории!',
                                widget=forms.TextInput(attrs={
                                    'class': 'form-control',
                                    'placeholder': 'Введите WB API токен'
    }))

    token_name = forms.CharField(label='Название токена',
                                required=False,
                                help_text='Например: "Основной аккаунт", "Второй магазин" и т.д.',
                                widget=forms.TextInput(attrs={
                                    'class': 'form-control',
                                    'placeholder': 'Название для идентификации токена'
    }))

    def clean(self):
        cleaned_data = super().clean()
        
        # Проверка максимального количества активных токенов
        active_tokens_count = UserWBToken.objects.get_active_tokens(
            user=self._get_user()
        ).count()
        
        if active_tokens_count >= 5:
            raise ValidationError('Максимальное количество токенов для одного пользователя - 5. Удалите один из существующих токенов перед добавлением нового.')
        
        return cleaned_data

    def _get_user(self):
        # Получаем пользователя из request (будет передан в представлении)
        if hasattr(self, 'user'):
            return self.user
        return None