from django import forms
from django.core.exceptions import ValidationError
from api_tokens.models import UserWBToken
from common.wb_api import normalize_wb_token_value
from api_tokens.security import token_fingerprint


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

    has_jem = forms.BooleanField(
        label='У меня есть подписка «Джем»',
        required=False,
        help_text='При подключении без «Джема» загружаем 7 завершённых дней, до 1 000 товаров за запрос. С «Джемом» запрашиваем отчёт за 30 дней.'
    )

    def clean_api_token_wb(self):
        token_value = normalize_wb_token_value(self.cleaned_data.get("api_token_wb"))
        if not token_value:
            raise ValidationError("Введите Basic Token WB API.")
        return token_value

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
    
class UserWbAPITokenEditForm(forms.Form):
    api_token_wb = forms.CharField(
        label='WB API токен',
        help_text='Введите новый API токен с правами на чтение на все категории!',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите новый WB API токен'
        })
    )

    def __init__(self, *args, **kwargs):
        self.token_instance = kwargs.pop('token_instance', None)
        super().__init__(*args, **kwargs)

    def clean_api_token_wb(self):
        api_token_wb = normalize_wb_token_value(self.cleaned_data.get('api_token_wb'))
        if not api_token_wb:
            raise ValidationError("Введите Basic Token WB API.")
        
        if self.token_instance and self.token_instance.user:
            # Проверяем, не используется ли уже этот токен у других активных токенов пользователя
            token_hash = token_fingerprint(api_token_wb)
            
            existing_tokens = UserWBToken.objects.filter(
                user=self.token_instance.user,
                deleted_at__isnull=True
            ).exclude(id=self.token_instance.id)
            
            if existing_tokens.filter(token_hash=token_hash).exists():
                raise ValidationError('Токен с таким значением уже существует среди ваших активных токенов.')
        
        return api_token_wb
