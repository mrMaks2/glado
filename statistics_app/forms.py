from django import forms
from datetime import timedelta
from api_tokens.models import UserWBToken

class StatisticsForm(forms.Form):
    CHOICE_TYPE = [
        ('article', 'По артикулу'),
        ('token', 'По токену (все артикулы)'),
    ]
    
    choice_type = forms.ChoiceField(
        choices=CHOICE_TYPE,
        initial='article',
        widget=forms.RadioSelect(attrs={
            'class': 'form-check-input',
        })
    )

    article = forms.CharField(
        label='Артикул товара',
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Введите артикул товара'
        })
    )

    token = forms.ModelChoiceField(
        queryset=UserWBToken.objects.none(),
        required=False,
        empty_label="Выберите токен",
        label='Токен',
        widget=forms.Select(attrs={
            'class': 'form-control',
        })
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
        super().__init__(*args, **kwargs)
        
        if self.user:
            # Фильтруем токены только для текущего пользователя
            self.fields['token'].queryset = UserWBToken.objects.filter(
                user=self.user, 
                is_active=True,
                deleted_at__isnull=True
            )

    def clean(self):
        cleaned_data = super().clean()
        choice_type = cleaned_data.get('choice_type')
        article = cleaned_data.get('article')
        token = cleaned_data.get('token')
        date_start = cleaned_data.get('date_start')
        date_end = cleaned_data.get('date_end')
        date_start_2 = cleaned_data.get('date_start_2')
        date_end_2 = cleaned_data.get('date_end_2')

        # Проверка выбора типа
        if choice_type == 'article' and not article:
            self.add_error('article', 'Для поиска по артикулу необходимо указать артикул')
        elif choice_type == 'token' and not token:
            self.add_error('token', 'Для поиска по токену необходимо выбрать токен')

        # Автоматически устанавливаем date_end_2, если заполнены date_start, date_end и date_start_2
        if date_start and date_end and date_start_2 and not date_end_2:
            # Вычисляем разницу в днях между date_start и date_end
            delta_days = (date_end - date_start).days
            
            # Устанавливаем date_end_2 как date_start_2 + delta_days дней
            cleaned_data['date_end_2'] = date_start_2 + timedelta(days=delta_days)

        return cleaned_data
    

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