from django import forms


class UserWbAPITokenForm(forms.Form):
    api_token_wb = forms.CharField(label='WB API токен',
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