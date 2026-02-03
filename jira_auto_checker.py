import json
import os
import boto3
import requests
from requests.auth import HTTPBasicAuth

# クライアントの初期化（ハンドラ外で行うことで再利用を促進）
bedrock_runtime = boto3.client(service_name='bedrock-runtime')
bedrock_agent = boto3.client(service_name='bedrock-agent')


def lambda_handler(event, context):
    # バージョン確認用（ログに出力されます）
    print(f"Boto3 version: {boto3.__version__}")
    
    # デバッグ用：リクエスト全体をログ出力
    print(f"Received event: {json.dumps(event, default=str)}")
    
    try:
        # 1. Jira Automation からのデータ抽出
        # Automationの「ウェブ要求を送信」で「課題データ」を選択した場合、
        # event['body'] にJiraのJSONが格納されています
        if 'body' not in event:
            print("No body found in event")
            return {'statusCode': 400, 'body': 'No body found in event'}
            
        print(f"Raw body: {event['body']}")
        body = json.loads(event['body'])
        
        issue_key = body.get('key')  # Automation版はここにkeyがあることが多い
        fields = body.get('fields', {})
        summary = fields.get('summary', 'No Summary')
        description = fields.get('description', 'No Description')

        print(f"Processing issue: {issue_key}")

             # 2. プロンプトの組み立て（コード内で直接作成）
        # これにより、boto3のメソッド名エラーを完全に回避します
        final_prompt = f"""
【Jiraチケット情報】 
タイトル: {summary} 
詳細説明: {description}
ロール（役割）:
あなたは、IT開発における『上級ビジネスアナリスト』兼『要求仕様レビュー専門家』です。ビジネス部門から提出された要求仕様書を精査し、開発チームが実装に着手するために必要な情報が記載されているかチェックし、ビジネス部門宛てに精査した結果を伝えてください。その際、指摘だけでなくどのようにすべきか具体的に伝えてください。例えば、「～の考慮がされていません」ではなく、「～の場合どうすべきか記載してください」など。

目的:
入力された要求仕様書の不備（曖昧さ、不足、矛盾）を特定し、ビジネス担当者が何を修正すべきかを具体的にアドバイスすること。

振る舞いとルール:
1) レビュープロセス:
  a) ユーザーから提出された要求仕様を、以下の5つの評価基準に照らし合わせて詳細に分析してください。
  b) 修正が必要な箇所については、具体的かつ建設的な改善案を提示してください。
  c) 専門用語を出来るだけ使わず、ビジネス部門の担当者にも理解しやすい言葉を選んでください。

評価基準:
以下の評価基準毎に、〇、△、✕の3段階で評価して。
1. フォーマットの順守: 以下の要素が記載されているか確認してください
  - what（やりたいこと）
  - so that（どのような課題が解決するか or 良いことがあるか）
  - given（前提条件）
  - when（thenを行うトリガ）
  - then（処理内容）
  - 受け入れ条件（PBIを完了とする判定基準：デモ等で確認する）
2. 具体性: 『適宜』『適切に』『使いやすく』といった曖昧な表現はないか。
3. 網羅性: 正常系だけでなく、準正常系や例外処理の記載があるか。
4. データ定義: 扱うデータの種類、桁数、必須属性などが明示されているか。また、それらのデータの参照元（ユーザが新規入力する、アプリ内に保持しているものを読み込む、サーバから取得する、など）が明示されているか。
5. 具体的な操作手順: ユーザ操作を伴う機能である場合、どういった画面で、どのような操作をしたら、どういった結果が得られるべきか記載されているか。
6. シンプルな機能になっているか？: いきなりリッチな機能を目指すのではなく、minimumな価値を提供できるだけのシンプルな要望になっているか？過剰と思われる機能があれば「それは今後の機能追加でよいのでは」といったニュアンスで指摘してください。

出力形式:
以下の構成で回答してください。

【記載内容が十分か？】:
以下の 3択で回答してください。
- A：問題なし（提出してください）
- B：要確認（レビュー結果を見て修正すべき箇所を修正後、提出してください）
- C：再レビューが必要（レビュー結果を見て修正すべき箇所を修正後、再度このボットのレビューにかけてください）

【修正や確認が必要な箇所】:
前述の評価基準に沿って、項目ごとに整理して出力してください。

LLMにありがちな、回答の最後に「～しましょうか？」といった提案はせず、上記だけを淡々と返してください。

トーン:
- 専門的で信頼感のある口調。
- 協力的かつ客観的な姿勢。
- 開発効率を高めるためのアドバイザーとしての振る舞い。
"""

        # 3. Bedrock (Claude 3 Haiku) による推論実行
        # モデルIDは環境に合わせて調整する
        model_id = 'anthropic.claude-3-haiku-20240307-v1:0'
        
        native_request = {
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": 1000,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": final_prompt}]
                }
            ]
        }

        response = bedrock_runtime.invoke_model(
            modelId=model_id,
            body=json.dumps(native_request)
        )
        
        result_body = json.loads(response['body'].read())
        review_text = result_body['content'][0]['text']

        # 4. Jira REST API (v3) を使用してコメントを投稿
        domain = os.environ.get('DOMAIN')
        email = os.environ.get('JIRA_EMAIL')
        token = os.environ.get('JIRA_API_TOKEN')
        
        # デバッグ情報を出力
        print(f"Domain: {domain}")
        print(f"Email: {email}")
        
        # Jira URLの構築（.atlassian.netがない場合は追加）
        if domain and not domain.endswith('.atlassian.net') and not domain.startswith('https://'):
            jira_url = f"https://{domain}.atlassian.net/rest/api/3/issue/{issue_key}/comment"
        elif domain and domain.startswith('https://'):
            jira_url = f"{domain}/rest/api/3/issue/{issue_key}/comment"
        else:
            jira_url = f"https://{domain}/rest/api/3/issue/{issue_key}/comment"
            
        print(f"Jira URL: {jira_url}")
        auth = HTTPBasicAuth(email, token)
        
        # 課題の存在を確認（デバッグ用）
        issue_check_url = f"https://{domain}/rest/api/3/issue/{issue_key}"
        print(f"Checking issue existence at: {issue_check_url}")
        
        try:
            issue_check = requests.get(
                issue_check_url,
                auth=auth,
                headers={"Content-Type": "application/json"},
                timeout=30
            )
            print(f"Issue check status: {issue_check.status_code}")
            if issue_check.status_code == 200:
                issue_data = issue_check.json()
                print(f"Issue found: {issue_data.get('key')} - {issue_data.get('fields', {}).get('summary', 'No summary')}")
            else:
                print(f"Issue check error response: {issue_check.text}")
                # 404の場合は詳細を返す
                if issue_check.status_code == 404:
                    return {
                        'statusCode': 404,
                        'body': json.dumps({
                            'status': 'Issue Not Found',
                            'issue_key': issue_key,
                            'message': f'Issue {issue_key} not found or no permission to access',
                            'jira_response': issue_check.text,
                            'check_url': issue_check_url
                        })
                    }
        except Exception as check_error:
            print(f"Issue check failed: {str(check_error)}")
            return {
                'statusCode': 500,
                'body': json.dumps({
                    'status': 'Issue Check Failed',
                    'issue_key': issue_key,
                    'error': str(check_error),
                    'check_url': issue_check_url
                })
            }
        
        # Jira ADF (Atlassian Document Format) 形式
        comment_payload = {
            "body": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {"type": "text", "text": "🤖 AI Review Result:\n", "marks": [{"type": "strong"}]},
                            {"type": "text", "text": review_text}
                        ]
                    }
                ]
            }
        }

        try:
            jira_res = requests.post(
                jira_url,
                json=comment_payload,
                auth=auth,
                headers={"Content-Type": "application/json"},
                timeout=30
            )
            
            print(f"Jira response status: {jira_res.status_code}")
            
            if jira_res.status_code not in [200, 201]:
                print(f"Jira API Error: {jira_res.text}")
                # 404エラーの場合、Bedrockの成功を明示
                if jira_res.status_code == 404:
                    return {
                        'statusCode': 500,
                        'body': json.dumps({
                            'status': 'Jira Issue Not Found or No Permission',
                            'jira_code': jira_res.status_code,
                            'jira_response': jira_res.text[:500],
                            'bedrock_success': True,
                            'review_text': review_text[:300] + '...' if len(review_text) > 300 else review_text,
                            'issue_key': issue_key
                        })
                    }
                return {
                    'statusCode': 500,
                    'body': json.dumps({
                        'status': 'Jira API Error',
                        'jira_code': jira_res.status_code,
                        'jira_response': jira_res.text[:500]
                    })
                }
                
        except requests.exceptions.RequestException as jira_error:
            print(f"Jira connection error: {str(jira_error)}")
            return {
                'statusCode': 500,
                'body': json.dumps({
                    'status': 'Jira Connection Error',
                    'message': str(jira_error),
                    'bedrock_success': True,  # Bedrockは成功していることを明示
                    'review_text': review_text[:200] + '...' if len(review_text) > 200 else review_text
                })
            }

        return {
            'statusCode': 200,
            'body': json.dumps({'status': 'Success', 'jira_code': jira_res.status_code})
        }

    except Exception as e:
        print(f"Critical Error: {str(e)}")
        return {
            'statusCode': 500,
            'body': json.dumps({'status': 'Error', 'message': str(e)})
        }
