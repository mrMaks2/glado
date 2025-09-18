from django.contrib.auth import authenticate, login, logout
from django.shortcuts import render, redirect
import requests
from accounts.forms import UserLoginForm, UserRegistrationForm, UserWbAPITokenForm
from accounts.models import UserWBToken
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('accounts.views')

url_for_art_list = 'https://content-api.wildberries.ru/content/v2/get/cards/list' # GET

def login_view(request):
    form = UserLoginForm(request.POST or None)
    _next = request.GET.get('next')
    if form.is_valid():
        username = form.cleaned_data.get('username')
        password = form.cleaned_data.get('password')
        user = authenticate(username=username, password=password)
        login(request, user)
        _next = _next or '/'
        return redirect(_next)
    return render(request, 'accounts/login.html', {'form': form})

def logout_view(request):
    logout(request)
    return redirect('/')

def registration_view(request):
    if request.method == 'POST':
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            new_user = form.save()
            return render(request, 'accounts/register_done.html', {'new_user': new_user})
        return render(request, 'accounts/register.html', {'form': form})
    else:
        form = UserRegistrationForm()
        return render(request, 'accounts/register.html', {'form': form})
    
def api_token_wb_register(request):
    # Проверка аутентификации пользователя
    if not request.user.is_authenticated:
        return redirect('accounts:login')  # Перенаправление на страницу входа
    
    if request.method == 'POST':
        form = UserWbAPITokenForm(request.POST)
        if form.is_valid():
            api_token_wb = form.cleaned_data.get('api_token_wb')
            token_name = form.cleaned_data.get('token_name') or 'Основной токен'

            if UserWBToken.objects.filter(user=request.user, token_name=token_name).exists():
                return render(request, 'accounts/api_token_register.html', {
                        'form': form,
                        'error': f'Токен с названием {token_name} уже существует.'
                    })

            headers = {
                'Authorization': api_token_wb
            }

            results = []

            params = {
                "settings": {
                    "cursor": {
                        "limit": 100
                    },
                    "filter": {
                        "withPhoto": -1
                    }
                }
            }

            try:
                response = requests.get(url_for_art_list, headers=headers, json=params)
                if response.status_code != 200:
                    return render(request, 'accounts/api_token_register.html', {
                        'form': form,
                        'error': f'Ошибка №{response.status_code} при получении данных. Проверьте правильность токена.'
                    })
                
                response_json = response.json()
                updatedAt = response_json.get('cursor', {}).get('updatedAt', '')
                nmID = response_json.get('cursor', {}).get('nmID', 0)
                total = response_json.get('cursor', {}).get('total', 0)

                for resp in response_json.get('cards', []):
                    results.append(resp.get('nmID', 0))

                while total > 99:
                    params = {
                        "settings": {
                            "cursor": {
                                "limit": 100,
                                "updatedAt": updatedAt,
                                "nmID": nmID
                            },
                            "filter": {
                                "withPhoto": -1
                            }
                        }
                    }

                    response = requests.get(url_for_art_list, headers=headers, json=params)
                    if response.status_code != 200:
                        return render(request, 'accounts/api_token_register.html', {
                            'form': form,
                            'error': f'Ошибка №{response.status_code} при получении дополнительных данных'
                        })
                    
                    response_json = response.json()
                    updatedAt = response_json.get('cursor', {}).get('updatedAt', '')
                    nmID = response_json.get('cursor', {}).get('nmID', 0)
                    total = response_json.get('cursor', {}).get('total', 0)

                    for resp in response_json.get('cards', []):
                        results.append(resp.get('nmID', 0))

                # Создаем или обновляем токен пользователя
                UserWBToken.objects.create(
                    user=request.user,
                    wb_api_token=api_token_wb,
                    token_name=token_name,
                    articul_numbers=results
                )
                
                return redirect('accounts:token_success')  # Перенаправление на страницу успеха

            except requests.RequestException as e:
                logger.error(f"Ошибка при запросе к WB API: {e}")
                return render(request, 'accounts/api_token_register.html', {
                    'form': form,
                    'error': f'Ошибка соединения с WB API: {e}'
                })
                
            except Exception as e:
                logger.error(f"Неожиданная ошибка: {e}")
                return render(request, 'accounts/api_token_register.html', {
                    'form': form,
                    'error': f'Произошла непредвиденная ошибка: {e}'
                })
            
    form = UserWbAPITokenForm()
    return render(request, 'accounts/api_token_register.html', {'form': form})

def token_success_view(request):
    if not request.user.is_authenticated:
        return redirect('accounts:login')
    
    return render(request, 'accounts/token_success.html')