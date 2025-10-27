from django import forms
from api_tokens.models import UserWBToken

class StocksOrdersForm(forms.Form):
    report_type = forms.ChoiceField(
        choices=[
            ('stocks', 'Остатки по складам'), 
            ('cluster_stocks', 'Остатки по кластерам'),
            ('orders', 'Заказы'), 
            ('needs', 'Потребности'), 
            ('turnover', 'Оборачиваемость')
        ],
        widget=forms.Select(attrs={'class': 'form-select'}),
        initial='stocks'
    )
    
    cab_num = forms.ModelChoiceField(
        required=False,
        label='Кабинет (токен)',
        queryset=UserWBToken.objects.none(),
        widget=forms.Select(attrs={'class': 'form-control'})
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        if self.user:
            self.fields['cab_num'].queryset = UserWBToken.objects.get_active_tokens(user=self.user)