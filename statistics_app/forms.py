from django import forms
from datetime import timedelta
from api_tokens.models import UserWBToken
from common.wb_api import get_accessible_wb_tokens

class StatisticsForm(forms.Form):
    article = forms.CharField(
        required=False,
        label='Артикул товара',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )
    token = forms.ModelChoiceField(
        required=False,
        label='Кабинет (токен)',
        queryset=UserWBToken.objects.none(),
        widget=forms.Select(attrs={'class': 'form-control'})
    )

    date_start = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker3',
            'placeholder': 'Введите дату начала периода'
        })
    )
    date_end = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker4',
            'placeholder': 'Введите дату конца периода'
        })
    )

    date_start_2 = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker5',
            'placeholder': 'Введите дату начала периода'
        })
    )
    date_end_2 = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker6',
            'placeholder': 'Дата окончания будет рассчитана автоматически'
        })
    )

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        self.allow_all = kwargs.pop('allow_all', False)
        super().__init__(*args, **kwargs)
        if self.user:
            self.fields['token'].queryset = get_accessible_wb_tokens(self.user)

    def clean(self):
        cleaned_data = super().clean()
        article = (cleaned_data.get('article') or '').strip()
        token = cleaned_data.get('token')

        if not self.allow_all and not article and not token:
            raise forms.ValidationError('Необходимо указать либо артикул товара, либо выбрать кабинет (токен).')

        date_start = cleaned_data.get('date_start')
        date_end = cleaned_data.get('date_end')
        date_start_2 = cleaned_data.get('date_start_2')
        date_end_2 = cleaned_data.get('date_end_2')

        if date_start and date_end and date_end < date_start:
            self.add_error('date_end', 'Дата окончания должна быть не раньше даты начала.')
            return cleaned_data
        if date_start and date_end and date_start_2 and not date_end_2:
            delta_days = (date_end - date_start).days
            cleaned_data['date_end_2'] = date_start_2 + timedelta(days=delta_days)
        return cleaned_data
    
    def get_choice_type(self):
        cleaned_data = self.cleaned_data if hasattr(self, 'cleaned_data') else {}
        article = (cleaned_data.get('article') or '').strip()
        token = cleaned_data.get('token')
        
        if article:
            return 'article'
        elif token:
            return 'token'
        return 'all' if self.allow_all else None
    

class RabochkaForm(forms.Form):

    article = forms.CharField(
        label='Артикул товара',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )

    date_start = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker6',
            'placeholder': 'Введите дату начала периода'
        })
    )
    date_end = forms.DateField(
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={
            'class': 'form-control datetimepicker-input',
            'data-target': '#datetimepicker7',
            'placeholder': 'Введите дату конца периода'
        })
    )

class CommentsForm(forms.Form):
    def __init__(self, *args, **kwargs):
        dates = kwargs.pop('dates', [])
        article_number = kwargs.pop('article_number', '')
        super().__init__(*args, **kwargs)
        
        # Динамически создаем поля для каждой даты
        for date in dates:
            self.fields[f'comment_{date}'] = forms.CharField(
                required=False,
                widget=forms.Textarea(attrs={
                    'class': 'form-control form-control-sm',
                    'placeholder': 'Комментарий...',
                    'rows': 2,
                    'data-date': date,
                    'data-article': article_number
                })
            )
