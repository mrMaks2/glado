from django import forms

from api_tokens.models import UserWBToken


class ProductCardForm(forms.Form):
    article = forms.CharField(
        label='Артикул товара',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )
    cabinet = forms.ModelChoiceField(
        queryset=UserWBToken.objects.none(),
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Кабинет (WB токен)',
        empty_label='Выберите кабинет'
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user and user.is_authenticated:
            self.fields['cabinet'].queryset = UserWBToken.objects.get_active_tokens(user=user).order_by('token_name')
