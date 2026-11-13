from django import forms
from api_tokens.models import UserWBToken
from common.wb_api import get_accessible_wb_tokens
from .models import UserResidual

class StocksOrdersForm(forms.Form):
    report_type = forms.ChoiceField(
        choices=[
            ('stocks', 'Остатки по складам'), 
            ('cluster_stocks', 'Остатки по кластерам'),
            ('orders', 'Заказы'), 
            ('needs', 'Потребности'), 
            ('turnover', 'Оборачиваемость')
        ],
        widget=forms.Select(attrs={'class': 'form-select', 'id': 'id_report_type'}),
        initial='stocks'
    )
    
    cab_num = forms.ModelChoiceField(
        required=False,
        label='Кабинет (токен)',
        queryset=UserWBToken.objects.none(),
        widget=forms.Select(attrs={'class': 'form-control'})
    )
    
    # Новые поля для потребностей (изначально скрыты)
    min_residual = forms.IntegerField(
        required=False,
        label='Минимальный остаток',
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'id': 'id_min_residual',
            'min': '0'
        })
    )
    
    period_multiplier = forms.ChoiceField(
        required=False,
        label='Период расчета',
        choices=[
            (1, '14 дней'),
            (2, '28 дней'),
            (3, '42 дня'),
            (4, '56 дней'),
            (5, '70 дней')
        ],
        widget=forms.Select(attrs={
            'class': 'form-control',
            'id': 'id_period_multiplier'
        }),
        initial=1
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        if self.user:
            self.fields['cab_num'].queryset = get_accessible_wb_tokens(self.user)
            
            # Устанавливаем значение по умолчанию для минимального остатка из БД
            try:
                user_residual = UserResidual.objects.get(user=self.user)
                self.fields['min_residual'].initial = user_residual.min_residual
            except UserResidual.DoesNotExist:
                self.fields['min_residual'].initial = 50  # Значение по умолчанию
